from __future__ import annotations

from flask import Flask

from app.routes.telegram_approval import telegram_trade_approval_webhook
from app.services import telegram_trade_approval as telegram


def _configure(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_APPROVAL_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_APPROVAL_USER_ID", "123456789")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s" * 40)


def test_telegram_callback_data_stays_within_telegram_64_byte_limit():
    callback_secret = "x" * 32
    proposal_id = 9223372036854775807
    assert len(f"a|{proposal_id}|{callback_secret}".encode("utf-8")) <= 64
    assert len(f"r|{proposal_id}|{callback_secret}".encode("utf-8")) <= 64


def test_send_trade_approval_message_uses_authorized_chat_and_inline_decisions(
    monkeypatch,
):
    _configure(monkeypatch)
    captured = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"message_id": 55}}

    def fake_post(url, *, json, timeout):
        captured.update({"url": url, "payload": json, "timeout": timeout})
        return Response()

    monkeypatch.setattr(telegram.requests, "post", fake_post)
    result = telegram.send_trade_approval_message(
        proposal={
            "proposal_id": 42,
            "callback_secret": "c" * 43,
            "expires_at": "2030-01-01T00:00:00+00:00",
        },
        snapshot={
            "symbol": "BTC/USDT", "side": "buy", "action": "open_long",
            "quantity": 0.01, "reference_price": 50000, "leverage": 2,
            "order_type": "limit", "execution_algo": "maker",
            "exchange": "demo-exchange", "market_type": "swap",
            "strategy_id": 12, "strategy_run_id": 34, "order_intent_id": 56,
            "client_order_id": "qd-client-1", "margin_mode": "isolated",
            "protection": {"stop_loss": 49000, "take_profit": 52000, "reduce_only": False},
        },
    )

    assert result["message_id"] == 55
    assert captured["payload"]["chat_id"] == -1001234567890
    keyboard = captured["payload"]["reply_markup"]["inline_keyboard"][0]
    assert keyboard[0]["callback_data"] == f"a|42|{'c' * 43}"
    assert keyboard[1]["callback_data"] == f"r|42|{'c' * 43}"
    message_text = captured["payload"]["text"]
    assert "BTC/USDT" in message_text
    assert "Dirección de orden: buy" in message_text
    assert "Tipo de orden: limit" in message_text
    assert "Exchange: demo-exchange" in message_text
    assert "Stop loss: 49000" in message_text
    assert "Take profit: 52000" in message_text
    assert "ID de orden cliente: qd-client-1" in message_text
    assert "NO ejecuta la orden" in message_text


def test_telegram_webhook_rejects_invalid_secret(monkeypatch):
    _configure(monkeypatch)
    app = Flask(__name__)
    app.add_url_rule(
        "/telegram",
        view_func=telegram_trade_approval_webhook,
        methods=["POST"],
    )

    response = app.test_client().post(
        "/telegram",
        json={"callback_query": {}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )
    assert response.status_code == 401


def test_telegram_webhook_dispatches_only_after_secret_validation(monkeypatch):
    _configure(monkeypatch)
    received = []
    from app.routes import telegram_approval as webhook_route
    monkeypatch.setattr(webhook_route, "handle_telegram_update", lambda update: received.append(update))
    app = Flask(__name__)
    app.add_url_rule(
        "/telegram",
        view_func=telegram_trade_approval_webhook,
        methods=["POST"],
    )

    update = {"callback_query": {"id": "cb-1", "data": "a|42|secret"}}
    response = app.test_client().post(
        "/telegram",
        json=update,
        headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 40},
    )

    assert response.status_code == 200
    assert received == [update]


def test_callback_records_decision_and_never_calls_execution(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def fake_decide(**kwargs):
        calls.append(("decision", kwargs))
        return {"proposal_id": 42, "status": "approved"}

    def fake_telegram_call(token, method, payload):
        calls.append((method, payload))
        return {}

    monkeypatch.setattr(telegram, "decide_trade_approval_proposal", fake_decide)
    monkeypatch.setattr(telegram, "_telegram_call", fake_telegram_call)
    telegram.handle_telegram_update({
        "callback_query": {
            "id": "callback-1",
            "data": f"a|42|{'z' * 43}",
            "from": {"id": 123456789},
            "message": {
                "message_id": 7,
                "chat": {"id": -1001234567890},
            },
        }
    })

    decision = calls[0][1]
    assert decision["proposal_id"] == 42
    assert decision["decision"] == "approved"
    assert decision["telegram_chat_id"] == -1001234567890
    assert decision["telegram_user_id"] == 123456789
    assert calls[1][0] == "answerCallbackQuery"
    assert calls[2][0] == "editMessageReplyMarkup"
    assert not any("execute" in str(call).lower() for call in calls)

def test_configure_telegram_webhook_registers_only_callback_updates(monkeypatch):
    _configure(monkeypatch)
    captured = {}

    def fake_call(token, method, payload):
        captured.update({"token": token, "method": method, "payload": payload})
        return {"url": payload["url"]}

    monkeypatch.setattr(telegram, "_telegram_call", fake_call)
    result = telegram.configure_telegram_webhook(
        "https://quantdinger.example.com/api/webhooks/telegram/trade-approval"
    )

    assert result["url"].startswith("https://")
    assert captured["method"] == "setWebhook"
    assert captured["payload"]["secret_token"] == "s" * 40
    assert captured["payload"]["allowed_updates"] == ["callback_query"]


def test_configure_telegram_webhook_rejects_non_https_url(monkeypatch):
    _configure(monkeypatch)
    try:
        telegram.configure_telegram_webhook(
            "http://quantdinger.example.com/api/webhooks/telegram/trade-approval"
        )
    except telegram.TelegramApprovalError:
        pass
    else:
        raise AssertionError("non-HTTPS Telegram webhook URL must be rejected")
