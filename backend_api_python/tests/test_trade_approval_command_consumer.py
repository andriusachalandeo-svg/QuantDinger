from __future__ import annotations

import hashlib
import json

from app.services import trade_approval_command_consumer as consumer


def _command(payload):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return {
        "id": 21,
        "proposal_id": 8,
        "user_id": 7,
        "payload_json": payload,
        "payload_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "fencing_token": 3,
    }


def test_consumer_records_fail_closed_preflight_and_never_executes(monkeypatch):
    payload = {"symbol": "BTC/USDT"}
    command = _command(payload)
    monkeypatch.setattr(consumer, "_claim_batch", lambda **kwargs: [command])
    monkeypatch.setattr(consumer, "_record_preflight", lambda **kwargs: True)
    called = []
    monkeypatch.setattr(
        "app.services.trade_approval_risk_review.review_approved_trade_snapshot",
        lambda **kwargs: called.append(kwargs) or {
            "passed": False, "execution_authorized": False,
            "violations": ["proposal.incomplete"],
        },
    )
    result = consumer.consume_approved_trade_commands(worker_id="test-worker")
    assert result == {"claimed": 1, "processed": 1, "blocked": 1, "stale_lease": 0}
    assert called == [{"user_id": 7, "snapshot": payload}]


def test_payload_hash_mismatch_is_blocked_without_risk_or_execution(monkeypatch):
    command = _command({"symbol": "BTC/USDT"})
    command["payload_json"] = {"symbol": "ETH/USDT"}
    monkeypatch.setattr(consumer, "_claim_batch", lambda **kwargs: [command])
    recorded = []
    monkeypatch.setattr(consumer, "_record_preflight", lambda **kwargs: recorded.append(kwargs) or True)
    monkeypatch.setattr(
        "app.services.trade_approval_risk_review.review_approved_trade_snapshot",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("risk review must not run")),
    )
    result = consumer.consume_approved_trade_commands(worker_id="test-worker")
    assert result["blocked"] == 1
    assert recorded[0]["report"]["violations"] == ["proposal.payload_hash_mismatch"]
    assert recorded[0]["report"]["execution_authorized"] is False


def test_lost_fencing_lease_does_not_count_as_processed(monkeypatch):
    monkeypatch.setattr(consumer, "_claim_batch", lambda **kwargs: [_command({"symbol": "BTC/USDT"})])
    monkeypatch.setattr(consumer, "_record_preflight", lambda **kwargs: False)
    monkeypatch.setattr(
        "app.services.trade_approval_risk_review.review_approved_trade_snapshot",
        lambda **kwargs: {"passed": False, "execution_authorized": False, "violations": ["blocked"]},
    )
    result = consumer.consume_approved_trade_commands(worker_id="old-worker")
    assert result == {"claimed": 1, "processed": 0, "blocked": 0, "stale_lease": 1}
