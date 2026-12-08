"""Fail-closed preflight for approved trade proposals.

This is an advisory risk review only. It never marks a command executable,
claims exchange funds are available, or submits an order. The current account
snapshot is strategy-position based and is not an exchange-authoritative
balance/quote check.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from app.services.live_trading.account_risk import account_risk_snapshot, account_risk_limits


_REQUIRED = ("strategy_id", "credential_id", "market_type", "symbol", "side",
             "quantity", "reference_price", "leverage")


def _positive_number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if number > 0 and number < float("inf") else 0.0


def review_approved_trade_snapshot(
    *, user_id: int, snapshot: Mapping[str, Any]
) -> dict[str, Any]:
    """Return an auditable preflight report; execution is always denied here."""
    if not isinstance(snapshot, Mapping):
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": ["proposal.invalid_snapshot"],
            "blocking_requirements": ["proposal_snapshot"],
        }

    missing = [key for key in _REQUIRED if snapshot.get(key) is None or str(snapshot.get(key)).strip() == ""]
    violations = [f"proposal.missing_{key}" for key in missing]
    side = str(snapshot.get("side") or "").strip().lower()
    if side not in {"buy", "sell", "long", "short"}:
        violations.append("proposal.invalid_side")

    numbers = {
        "strategy_id": _positive_number(snapshot.get("strategy_id")),
        "credential_id": _positive_number(snapshot.get("credential_id")),
        "quantity": _positive_number(snapshot.get("quantity")),
        "reference_price": _positive_number(snapshot.get("reference_price")),
        "leverage": _positive_number(snapshot.get("leverage")),
    }
    for key, value in numbers.items():
        if value <= 0 and f"proposal.missing_{key}" not in violations:
            violations.append(f"proposal.invalid_{key}")

    if violations:
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": violations,
            "blocking_requirements": ["complete_immutable_proposal"],
        }

    try:
        strategy_id = int(numbers["strategy_id"])
        credential_id = int(numbers["credential_id"])
        if float(strategy_id) != numbers["strategy_id"] or float(credential_id) != numbers["credential_id"]:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": ["proposal.invalid_account_reference"],
            "blocking_requirements": ["valid_strategy_and_credential"],
        }

    risk = account_risk_snapshot(
        user_id=int(user_id),
        credential_id=credential_id,
        market_type=str(snapshot["market_type"]),
        strategy_id=strategy_id,
        proposed_symbol=str(snapshot["symbol"]),
        proposed_side=side,
        proposed_quantity=numbers["quantity"],
        proposed_price=numbers["reference_price"],
        proposed_leverage=numbers["leverage"],
        limits=account_risk_limits({"trading_config": snapshot.get("trading_config", {})}),
    )
    risk_violations = list(risk.get("violations") or [])
    blockers = [
        "exchange_authoritative_available_balance",
        "fresh_exchange_quote_and_price_deviation",
        "spread_slippage_and_market_status",
        "stop_loss_and_order_type_validation",
        "global_kill_switch_and_account_permission",
        "broker_idempotency_and_reconciliation",
    ]
    if not risk.get("allowed"):
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": risk_violations or ["account_risk.unavailable"],
            "account_risk": risk,
            "blocking_requirements": blockers,
        }

    # Deliberately no transition to READY: this repository's current account
    # snapshot cannot prove exchange free collateral or a fresh executable quote.
    return {
        "passed": False,
        "execution_authorized": False,
        "violations": [],
        "account_risk": risk,
        "blocking_requirements": blockers,
        "reason": "preflight_only_execution_gate_remains_closed",
    }
