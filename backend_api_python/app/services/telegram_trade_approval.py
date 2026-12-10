"""Telegram delivery and authenticated callback handling for trade approvals.

Telegram decisions are persisted only. This module never submits exchange orders.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any, Mapping
from urllib.parse import urlparse

import requests

from app.services.trade_approval_service import (
    TradeApprovalError,
    create_trade_approval_proposal,
    decide_trade_approval_proposal,
)
from app.utils.db import get_db_connection


TELEGRAM_API_TIMEOUT_SECONDS = 8


class TelegramApprovalError(RuntimeError):
    """Telegram approval delivery or callback validation failed."""


def _telegram_config() -> tuple[str, int, int, str]:
    token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_raw = str(os.getenv("TELEGRAM_APPROVAL_CHAT_ID") or "").strip()
    user_raw = str(os.getenv("TELEGRAM_APPROVAL_USER_ID") or "").strip()
    webhook_secret = str(os.getenv("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not token or not chat_raw or not user_raw or not webhook_secret:
        raise TelegramApprovalError(
            "Telegram approval is not configured; set bot token, chat ID, user ID and webhook secret."
        )
    try:
        chat_id, user_id = int(chat_raw), int(user_raw)
    except ValueError as exc:
        raise TelegramApprovalError("Telegram chat and user IDs must be integers.") from exc
    if chat_id == 0 or user_id <= 0 or len(webhook_secret) < 32:
        raise TelegramApprovalError("Telegram approval configuration is invalid.")
    return token, chat_id, user_id, webhook_secret


def _telegram_call(token: str, method: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=dict(payload),
            timeout=TELEGRAM_API_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise TelegramApprovalError(f"Telegram {method} request failed.") from exc
    if not isinstance(body, dict) or body.get("ok") is not True:
        raise TelegramApprovalError(f"Telegram {method} was rejected.")
    return body.get("result") or {}


def configure_telegram_webhook(webhook_url: str | None = None) -> dict[str, Any]:
    """Register the HTTPS callback endpoint with Telegram using its secret header."""
    token, _chat_id, _user_id, webhook_secret = _telegram_config()
    target = str(webhook_url or os.getenv("TELEGRAM_WEBHOOK_URL") or "").strip()
    parsed = urlparse(target)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise TelegramApprovalError("TELEGRAM_WEBHOOK_URL must be a public HTTPS URL.")
    return _telegram_call(token, "setWebhook", {
        "url": target,
        "secret_token": webhook_secret,
        "allowed_updates": ["callback_query"],
        "drop_pending_updates": False,
    })


def _proposal_message(snapshot: Mapping[str, Any], proposal_id: int, expires_at: str) -> str:
    fields = (
        ("symbol", "Activo"),
        ("side", "Dirección de orden"),
        ("action", "Acción"),
        ("order_type", "Tipo de orden"),
        ("execution_algo", "Algoritmo"),
        ("quantity", "Cantidad"),
        ("amount", "Importe estimado"),
        ("reference_price", "Precio de referencia"),
        ("price", "Precio límite"),
        ("leverage", "Apalancamiento"),
        ("margin_mode", "Margen"),
        ("market_type", "Mercado"),
        ("exchange", "Exchange"),
        ("account", "Cuenta"),
        ("credential_id", "ID de cuenta vinculada"),
        ("strategy_id", "ID de estrategia"),
        ("strategy_run_id", "ID de ejecución"),
        ("order_intent_id", "ID de intención"),
        ("client_order_id", "ID de orden cliente"),
        ("stop_loss", "Stop loss"),
        ("take_profit", "Take profit"),
        ("estimated_risk", "Riesgo estimado"),
        ("risk_pct", "Riesgo porcentual"),
        ("time_in_force", "Vigencia"),
        ("quote_timestamp", "Marca temporal de señal"),
        ("strategy_name", "Estrategia"),
    )
    lines = [
        "QUANTDINGER · AUTORIZACIÓN DE OPERACIÓN",
        f"Propuesta: #{int(proposal_id)}",
        "",
    ]
    for key, label in fields:
        value = snapshot.get(key)
        if value is not None and str(value).strip():
            lines.append(f"{label}: {str(value)[:180]}")
    protection = snapshot.get("protection")
    if isinstance(protection, Mapping):
        for key, label in (("stop_loss", "Stop loss"), ("take_profit", "Take profit"),
                           ("trailing_stop", "Trailing stop"), ("reduce_only", "Reduce-only")):
            value = protection.get(key)
            if value is not None and str(value).strip():
                lines.append(f"{label}: {str(value)[:180]}")
    lines.extend([
        "",
        "IMPORTANTE: aprobar solo registra tu decisión; NO ejecuta la orden.",
        "La revisión de riesgo posterior puede rechazarla. Verifica activo, dirección, cantidad, precio y protecciones.",
        f"Vence: {expires_at}",
    ])
    return "\n".join(lines)[:3900]


def send_trade_approval_message(
    *, proposal: Mapping[str, Any], snapshot: Mapping[str, Any]
) -> dict[str, Any]:
    token, chat_id, _user_id, _secret = _telegram_config()
    proposal_id = int(proposal.get("proposal_id") or 0)
    callback_secret = str(proposal.get("callback_secret") or "")
    if proposal_id <= 0 or len(callback_secret) < 32:
        raise TelegramApprovalError("Trade proposal callback credentials are invalid.")

    approve_data = f"a|{proposal_id}|{callback_secret}"
    reject_data = f"r|{proposal_id}|{callback_secret}"
    if len(approve_data.encode("utf-8")) > 64 or len(reject_data.encode("utf-8")) > 64:
        raise TelegramApprovalError("Telegram callback data exceeds its 64-byte limit.")

    return _telegram_call(token, "sendMessage", {
        "chat_id": chat_id,
        "text": _proposal_message(snapshot, proposal_id, str(proposal.get("expires_at") or "")),
        "reply_markup": {
            "inline_keyboard": [[
                {"text": "✅ Aprobar", "callback_data": approve_data},
                {"text": "❌ Rechazar", "callback_data": reject_data},
            ]]
        },
        "disable_web_page_preview": True,
    })


def _existing_proposal_for_idempotency(
    *, idempotency_key: str, snapshot: Mapping[str, Any]
) -> dict[str, Any] | None:
    canonical = json.dumps(
        snapshot,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    snapshot_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    with get_db_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT id, proposal_key, status, snapshot_sha256, expires_at,
                       execution_command_id
                FROM qd_trade_approval_proposals
                WHERE idempotency_key = %s
                LIMIT 1
                """,
                (str(idempotency_key),),
            )
            row = cur.fetchone()
        finally:
            cur.close()
    if not row:
        return None
    existing_hash = str(row.get("snapshot_sha256") or "")
    if not hmac.compare_digest(existing_hash, snapshot_hash):
        raise TelegramApprovalError(
            "An idempotency key was reused with a different trade proposal."
        )
    return {
        "proposal_id": int(row.get("id") or 0),
        "proposal_key": str(row.get("proposal_key") or ""),
        "status": str(row.get("status") or ""),
        "expires_at": str(row.get("expires_at") or ""),
        "execution_command_id": int(row.get("execution_command_id") or 0),
        "existing": True,
        "telegram_message_id": 0,
    }


def create_and_send_trade_approval_proposal(
    *,
    user_id: int,
    snapshot: Mapping[str, Any],
    idempotency_key: str,
    expires_in_seconds: int = 180,
) -> dict[str, Any]:
    """Persist and deliver one proposal; cancel it if Telegram delivery fails."""
    _token, chat_id, telegram_user_id, _secret = _telegram_config()
    existing = _existing_proposal_for_idempotency(
        idempotency_key=idempotency_key,
        snapshot=snapshot,
    )
    if existing is not None:
        return existing
    proposal = create_trade_approval_proposal(
        user_id=user_id,
        snapshot=snapshot,
        idempotency_key=idempotency_key,
        telegram_chat_id=chat_id,
        telegram_user_id=telegram_user_id,
        expires_in_seconds=expires_in_seconds,
    )
    try:
        message = send_trade_approval_message(proposal=proposal, snapshot=snapshot)
    except Exception:
        _cancel_undelivered_proposal(int(proposal["proposal_id"]))
        raise
    return {
        "proposal_id": proposal["proposal_id"],
        "proposal_key": proposal["proposal_key"],
        "status": proposal["status"],
        "expires_at": proposal["expires_at"],
        "snapshot_sha256": proposal["snapshot_sha256"],
        "telegram_message_id": int(message.get("message_id") or 0),
    }


def _cancel_undelivered_proposal(proposal_id: int) -> None:
    with get_db_connection() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                UPDATE qd_trade_approval_proposals
                SET status = 'cancelled', updated_at = NOW()
                WHERE id = %s AND status = 'pending_approval'
                RETURNING id
                """,
                (int(proposal_id),),
            )
            if cur.fetchone():
                cur.execute(
                    """
                    INSERT INTO qd_trade_approval_events
                        (proposal_id, event_type, actor_type, actor_id, event_json)
                    VALUES (%s, 'telegram_delivery_failed', 'system',
                            'telegram_trade_approval', '{}'::jsonb)
                    """,
                    (int(proposal_id),),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


def telegram_webhook_secret_matches(supplied: str | None) -> bool:
    try:
        _token, _chat_id, _user_id, expected = _telegram_config()
    except TelegramApprovalError:
        return False
    return bool(supplied) and hmac.compare_digest(str(supplied), expected)


def handle_telegram_update(update: Mapping[str, Any]) -> None:
    """Record a callback decision; never executes the approved trade."""
    callback = update.get("callback_query") if isinstance(update, Mapping) else None
    if not isinstance(callback, Mapping):
        return
    callback_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    actor = callback.get("from") or {}
    message = callback.get("message") or {}
    if not isinstance(actor, Mapping) or not isinstance(message, Mapping):
        raise TelegramApprovalError("Malformed Telegram callback.")
    chat = message.get("chat") or {}
    if not isinstance(chat, Mapping):
        raise TelegramApprovalError("Malformed Telegram callback chat.")
    token, _expected_chat, _expected_user, _secret = _telegram_config()

    answer_text = "No se pudo procesar la decisión."
    decision_recorded = False
    try:
        parts = data.split("|", 2)
        if len(parts) != 3 or parts[0] not in {"a", "r"}:
            raise TradeApprovalError("Invalid callback data.")
        decision = "approved" if parts[0] == "a" else "rejected"
        result = decide_trade_approval_proposal(
            proposal_id=int(parts[1]),
            decision=decision,
            callback_secret=parts[2],
            telegram_chat_id=int(chat.get("id") or 0),
            telegram_user_id=int(actor.get("id") or 0),
        )
        answer_text = {
            "approved": "Aprobación registrada. Pendiente de validación de riesgo.",
            "rejected": "Operación rechazada.",
            "expired": "La propuesta ha vencido.",
        }.get(str(result.get("status")), "La propuesta ya no está disponible.")
        decision_recorded = str(result.get("status")) in {"approved", "rejected", "expired"}
    except (TradeApprovalError, TypeError, ValueError, OverflowError):
        answer_text = "No autorizado, inválido o vencido."
    finally:
        if callback_id:
            _telegram_call(token, "answerCallbackQuery", {
                "callback_query_id": callback_id,
                "text": answer_text,
                "show_alert": False,
            })
        try:
            message_id = int(message.get("message_id") or 0)
            chat_id = int(chat.get("id") or 0)
        except (TypeError, ValueError, OverflowError):
            message_id, chat_id = 0, 0
        if decision_recorded and message_id > 0 and chat_id != 0:
            _telegram_call(token, "editMessageReplyMarkup", {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": []},
            })
