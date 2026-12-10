"""Durable consumer for Telegram-approved trade commands.

This worker performs a fail-closed risk preflight only. It never creates broker
clients, submits orders, or transitions a command to an executable state.
"""
from __future__ import annotations

import hashlib
import json
import socket
import uuid
from typing import Any

from app.utils.db import get_db_connection


def _canonical_payload(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _decode_payload(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


def _claim_batch(*, batch_size: int, lease_seconds: int, worker_id: str) -> list[dict]:
    """Claim a bounded batch using row locks and a monotonically increasing fence."""
    with get_db_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                WITH candidates AS (
                    SELECT c.id
                    FROM qd_trade_approval_commands c
                    JOIN qd_trade_approval_proposals p ON p.id = c.proposal_id
                    WHERE (
                        c.status = 'pending_risk'
                        OR (c.status = 'risk_claimed' AND c.lease_expires_at < NOW())
                    )
                    AND p.status = 'approved'
                    ORDER BY c.created_at, c.id
                    LIMIT %s
                    FOR UPDATE OF c SKIP LOCKED
                )
                UPDATE qd_trade_approval_commands c
                SET status = 'risk_claimed',
                    lease_owner = %s,
                    lease_expires_at = NOW() + (%s * INTERVAL '1 second'),
                    fencing_token = c.fencing_token + 1,
                    attempts = c.attempts + 1,
                    updated_at = NOW()
                FROM candidates
                WHERE c.id = candidates.id
                RETURNING c.id, c.proposal_id, c.user_id, c.payload_json,
                          c.payload_sha256, c.idempotency_key, c.fencing_token
                """,
                (int(batch_size), worker_id, int(lease_seconds)),
            )
            rows = cur.fetchall() or []
            conn.commit()
            return [dict(row) for row in rows]
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def _record_preflight(*, command: dict, worker_id: str, report: dict) -> bool:
    """Persist a terminal fail-closed result only for the current lease/fence."""
    command_id = int(command["id"])
    proposal_id = int(command["proposal_id"])
    report_json = json.dumps(report, ensure_ascii=False, default=str)
    with get_db_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                UPDATE qd_trade_approval_commands
                SET status = 'risk_rejected',
                    risk_result_json = %s::jsonb,
                    last_error = %s,
                    lease_owner = '',
                    lease_expires_at = NULL,
                    updated_at = NOW()
                WHERE id = %s AND status = 'risk_claimed'
                  AND lease_owner = %s AND fencing_token = %s
                RETURNING id
                """,
                (
                    report_json,
                    "; ".join(report.get("violations") or report.get("blocking_requirements") or [])[:1000],
                    command_id, worker_id, int(command["fencing_token"]),
                ),
            )
            updated = cur.fetchone()
            if not updated:
                conn.rollback()
                return False

            cur.execute(
                """
                UPDATE qd_trade_approval_proposals
                SET status = 'risk_rejected', updated_at = NOW()
                WHERE id = %s AND status = 'approved'
                """,
                (proposal_id,),
            )
            cur.execute(
                """
                INSERT INTO qd_trade_approval_events
                    (proposal_id, event_type, actor_type, actor_id, event_json)
                VALUES (%s, 'risk_preflight_blocked', 'risk_engine', %s, %s::jsonb)
                """,
                (proposal_id, worker_id, report_json),
            )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def consume_approved_trade_commands(
    *, batch_size: int = 10, lease_seconds: int = 120, worker_id: str | None = None
) -> dict[str, int]:
    """Consume approved commands and record fail-closed preflight outcomes."""
    batch_size = max(1, min(int(batch_size), 100))
    lease_seconds = max(30, min(int(lease_seconds), 900))
    worker_id = (worker_id or f"trade-approval-risk:{socket.gethostname()}:{uuid.uuid4().hex[:12]}")[:128]
    claimed = _claim_batch(batch_size=batch_size, lease_seconds=lease_seconds, worker_id=worker_id)

    from app.services.trade_approval_risk_review import review_approved_trade_snapshot

    processed = 0
    blocked = 0
    stale = 0
    for command in claimed:
        try:
            payload = _decode_payload(command.get("payload_json"))
            canonical = _canonical_payload(payload)
            actual_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if not isinstance(payload, dict) or actual_hash != str(command.get("payload_sha256") or ""):
                report = {
                    "passed": False,
                    "execution_authorized": False,
                    "violations": ["proposal.payload_hash_mismatch"],
                    "blocking_requirements": ["immutable_payload_integrity"],
                }
            else:
                report = review_approved_trade_snapshot(
                    user_id=int(command["user_id"]), snapshot=payload
                )
                # Independent read-only broker probe. This is diagnostic only:
                # it is deliberately NOT passed as authoritative risk evidence,
                # because balance parsing, executable bid/ask, market status,
                # permissions, kill switch and idempotency are not yet unified.
                try:
                    from app.services.trade_approval_exchange_probe import collect_readonly_exchange_probe
                    report["exchange_readonly_probe"] = collect_readonly_exchange_probe(
                        user_id=int(command["user_id"]),
                        credential_id=int(payload["credential_id"]),
                        market_type=str(payload["market_type"]),
                        symbol=str(payload["symbol"]),
                    )
                except Exception:
                    report["exchange_readonly_probe"] = {
                        "status": "unavailable",
                        "execution_authorized": False,
                        "reason": "probe_internal_error",
                    }
                report["execution_authorized"] = False
                report["consumer"] = "telegram_approval_risk_preflight"
        except Exception as exc:
            # Any parser, DB-backed risk snapshot, or unexpected failure vetoes.
            report = {
                "passed": False,
                "execution_authorized": False,
                "violations": ["risk_preflight.internal_error"],
                "error_type": type(exc).__name__,
                "blocking_requirements": ["successful_independent_risk_review"],
            }

        saved = _record_preflight(command=command, worker_id=worker_id, report=report)
        if saved:
            processed += 1
            blocked += 1
        else:
            stale += 1

    return {"claimed": len(claimed), "processed": processed, "blocked": blocked, "stale_lease": stale}
