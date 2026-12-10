"""Fail-closed preflight for approved trade proposals.

This is an advisory risk review only. It never marks a command executable,
claims exchange funds are available, or submits an order. The current account
snapshot is strategy-position based and is not an exchange-authoritative
balance/quote check.
"""
from __future__ import annotations

import json
import math
import time
from typing import Any, Mapping

from app.services.live_trading.account_risk import account_risk_snapshot, account_risk_limits
from app.services.live_trading.leg_context import credential_id_from_exchange_config
from app.utils.db import get_db_connection


_REQUIRED = ("strategy_id", "credential_id", "market_type", "symbol", "side",
             "quantity", "reference_price", "leverage")


def _positive_number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if number > 0 and number < float("inf") else 0.0


def _json_object(value: Any) -> dict:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _normalize_market_type(value: Any) -> str:
    market = str(value or "").strip().lower()
    return "swap" if market in {"future", "futures", "perp", "perpetual"} else market


def _strategy_scope_violations(
    *, user_id: int, strategy_id: int, credential_id: int, market_type: str
) -> list[str]:
    """Ensure the proposal's strategy belongs to this user and trading account."""
    with get_db_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT id, execution_mode, market_type, exchange_config, trading_config
                FROM qd_strategies_trading
                WHERE id = %s AND user_id = %s
                LIMIT 1
                """,
                (int(strategy_id), int(user_id)),
            )
            row = cur.fetchone()
        finally:
            cur.close()
    if not row:
        return ["proposal.strategy_not_owned_by_user"]

    if isinstance(row, Mapping):
        execution_mode = row.get("execution_mode")
        strategy_market = row.get("market_type")
        exchange_config = _json_object(row.get("exchange_config"))
        trading_config = _json_object(row.get("trading_config"))
    else:
        execution_mode, strategy_market, raw_exchange, raw_trading = row[1:5]
        exchange_config = _json_object(raw_exchange)
        trading_config = _json_object(raw_trading)

    violations = []
    if str(execution_mode or "").strip().lower() != "live":
        violations.append("proposal.strategy_not_live")
    if _normalize_market_type(strategy_market) != _normalize_market_type(market_type):
        violations.append("proposal.strategy_market_mismatch")

    configured_credential = (
        credential_id_from_exchange_config(exchange_config)
        or int(_positive_number(trading_config.get("credential_id")))
    )
    if configured_credential <= 0 or configured_credential != int(credential_id):
        violations.append("proposal.strategy_credential_mismatch")
    return violations


def validate_authoritative_exchange_evidence(
    *, evidence: Mapping[str, Any] | None, policy: Mapping[str, Any] | None,
    now: float | None = None,
) -> list[str]:
    """Validate trusted adapter evidence against an explicit account risk policy.

    Evidence must be fetched server-side from the selected broker/account after
    approval. It must never be copied from the Telegram proposal or user input.
    Missing evidence or policy is a veto.
    """
    if not isinstance(evidence, Mapping) or not isinstance(policy, Mapping):
        return ["exchange.authoritative_evidence_unavailable"]

    required = (
        "free_collateral", "required_margin", "bid", "ask", "quote_timestamp",
        "market_status", "account_permission", "kill_switch_active",
        "spread_bps", "estimated_slippage_bps", "idempotency_supported",
    )
    missing = [key for key in required if key not in evidence or evidence.get(key) is None]
    if missing:
        return [f"exchange.missing_{key}" for key in missing]

    def finite_number(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return number if math.isfinite(number) and number >= 0 else 0.0

    violations = []
    free = finite_number(evidence.get("free_collateral"))
    required_margin = finite_number(evidence.get("required_margin"))
    bid = finite_number(evidence.get("bid"))
    ask = finite_number(evidence.get("ask"))
    spread = finite_number(evidence.get("spread_bps"))
    slippage = finite_number(evidence.get("estimated_slippage_bps"))
    quote_ts = finite_number(evidence.get("quote_timestamp"))
    max_age = finite_number(policy.get("quote_max_age_seconds"))
    max_spread = finite_number(policy.get("max_spread_bps"))
    max_slippage = finite_number(policy.get("max_slippage_bps"))
    max_deviation = finite_number(policy.get("max_price_deviation_bps"))
    reference = finite_number(evidence.get("reference_price"))
    executable = finite_number(evidence.get("executable_price"))

    if not all((max_age, max_spread, max_slippage, max_deviation)):
        violations.append("exchange.risk_policy_thresholds_missing_or_invalid")
    if free <= 0 or required_margin <= 0 or free < required_margin:
        violations.append("exchange.insufficient_free_collateral")
    if bid <= 0 or ask <= 0 or ask < bid:
        violations.append("exchange.invalid_order_book")
    if quote_ts <= 0 or (float(now if now is not None else time.time()) - quote_ts) > max_age:
        violations.append("exchange.quote_stale")
    if str(evidence.get("market_status") or "").strip().lower() != "open":
        violations.append("exchange.market_not_open")
    if evidence.get("account_permission") is not True:
        violations.append("exchange.account_permission_denied")
    if evidence.get("kill_switch_active") is not False:
        violations.append("exchange.kill_switch_active_or_unknown")
    if spread > max_spread:
        violations.append("exchange.spread_exceeds_policy")
    if slippage > max_slippage:
        violations.append("exchange.slippage_exceeds_policy")
    if reference <= 0 or executable <= 0:
        violations.append("exchange.executable_price_missing")
    elif abs(executable - reference) / reference * 10000 > max_deviation:
        violations.append("exchange.price_deviation_exceeds_policy")
    if evidence.get("idempotency_supported") is not True:
        violations.append("exchange.idempotency_unavailable")
    return violations


def review_approved_trade_snapshot(
    *, user_id: int, snapshot: Mapping[str, Any],
    exchange_evidence: Mapping[str, Any] | None = None,
    exchange_risk_policy: Mapping[str, Any] | None = None,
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

    # Closing/reducing orders need a position-specific review. Treating the
    # exchange order side ("sell" to close a long) as a new short exposure
    # would misstate risk, so this generic preflight must reject them.
    action = str(snapshot.get("action") or "").strip().lower()
    if action.startswith(("close_", "reduce_")):
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": ["proposal.position_aware_close_review_required"],
            "blocking_requirements": ["authoritative_position_and_reduce_only_validation"],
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

    try:
        scope_violations = _strategy_scope_violations(
            user_id=int(user_id),
            strategy_id=strategy_id,
            credential_id=credential_id,
            market_type=str(snapshot["market_type"]),
        )
    except Exception:
        scope_violations = ["proposal.strategy_scope_unavailable"]
    if scope_violations:
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": scope_violations,
            "blocking_requirements": ["verified_user_strategy_and_exchange_account_scope"],
        }

    # Account exposure logic treats the short direction explicitly; normalize
    # common order-side vocabulary before projecting the proposed position.
    risk_side = {"buy": "long", "sell": "short"}.get(side, side)
    risk = account_risk_snapshot(
        user_id=int(user_id),
        credential_id=credential_id,
        market_type=str(snapshot["market_type"]),
        strategy_id=strategy_id,
        proposed_symbol=str(snapshot["symbol"]),
        proposed_side=risk_side,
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

    exchange_violations = validate_authoritative_exchange_evidence(
        evidence=exchange_evidence, policy=exchange_risk_policy
    )
    if exchange_violations:
        return {
            "passed": False,
            "execution_authorized": False,
            "violations": exchange_violations,
            "account_risk": risk,
            "blocking_requirements": blockers,
            "reason": "authoritative_exchange_evidence_rejected_or_unavailable",
        }

    # Even a valid evidence package is not an execution authorization. A
    # separate broker-boundary gate and reconciliation/idempotency workflow
    # must be implemented and reviewed before any command can become executable.
    return {
        "passed": False,
        "execution_authorized": False,
        "violations": [],
        "account_risk": risk,
        "blocking_requirements": [
            "broker_boundary_execution_authorization",
            "post_order_broker_reconciliation",
            "position_aware_stop_loss_and_order_semantics",
        ],
        "reason": "preflight_only_execution_gate_remains_closed",
    }
