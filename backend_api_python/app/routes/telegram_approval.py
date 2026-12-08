"""Telegram webhook endpoint for supervised trade approval callbacks."""
from __future__ import annotations

from flask import Flask, jsonify, request

from app.services.telegram_trade_approval import (
    TelegramApprovalError,
    handle_telegram_update,
    telegram_webhook_secret_matches,
)


def telegram_trade_approval_webhook():
    supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not telegram_webhook_secret_matches(supplied_secret):
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    if request.content_length is not None and request.content_length > 65_536:
        return jsonify({"ok": False, "error": "payload_too_large"}), 413

    update = request.get_json(silent=True)
    if not isinstance(update, dict):
        return jsonify({"ok": False, "error": "invalid_update"}), 400

    try:
        handle_telegram_update(update)
    except TelegramApprovalError:
        return jsonify({"ok": False, "error": "telegram_unavailable"}), 503
    return jsonify({"ok": True}), 200


def register_telegram_approval_webhook(app: Flask) -> None:
    app.add_url_rule(
        "/api/webhooks/telegram/trade-approval",
        endpoint="telegram_trade_approval_webhook",
        view_func=telegram_trade_approval_webhook,
        methods=["POST"],
    )
