from __future__ import annotations

import inspect
from importlib import import_module

import pytest
from flask import Flask

from app.services.grid.exchange_orders import (
    execute_grid_market_order,
    place_grid_limit_order,
)
from app.services.live_trading.base import LiveTradingError
from app.services.pending_order_worker import PendingOrderWorker
from app.utils.live_execution_gate import (
    is_live_order_mutation_request,
    require_supervised_live_approval,
)


def test_live_submission_gate_fails_closed():
    with pytest.raises(LiveTradingError, match="telegram_supervised_approval_not_integrated"):
        require_supervised_live_approval()


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("POST", "/api/alpaca/order", True),
        ("DELETE", "/api/alpaca/order/123", True),
        ("POST", "/api/ibkr/order", True),
        ("DELETE", "/api/ibkr/order/123", True),
        ("POST", "/api/openapi-brokers/forthright/close-position", True),
        ("GET", "/api/alpaca/orders", False),
        ("GET", "/api/ibkr/order/123", False),
        ("POST", "/api/alpaca/connect", False),
        ("POST", "/api/openapi-brokers/forthright/unlock", False),
    ],
)
def test_direct_broker_mutation_route_classifier(method, path, expected):
    assert is_live_order_mutation_request(method, path) is expected


def test_grid_limit_execution_is_blocked_before_exchange_client_call():
    class Client:
        def place_limit_order(self, **_kwargs):
            pytest.fail("exchange must not receive a grid order")

    with pytest.raises(LiveTradingError, match="telegram_supervised_approval_not_integrated"):
        place_grid_limit_order(
            Client(),
            symbol="BTC/USDT",
            side="buy",
            quantity=0.01,
            price=60000,
            market_type="swap",
            exchange_config={"exchange_id": "binance"},
        )


def test_grid_market_execution_is_blocked_before_exchange_leverage_or_order_calls():
    class Client:
        def set_leverage(self, **_kwargs):
            pytest.fail("grid must not mutate exchange leverage")

        def place_market_order(self, **_kwargs):
            pytest.fail("exchange must not receive a grid market order")

    with pytest.raises(LiveTradingError, match="telegram_supervised_approval_not_integrated"):
        execute_grid_market_order(
            Client(),
            symbol="BTC/USDT",
            signal_type="open_long",
            quantity=0.01,
            market_type="swap",
            exchange_config={"exchange_id": "bitget"},
        )


def test_pending_live_order_is_marked_failed_before_context_or_client_creation():
    worker = PendingOrderWorker.__new__(PendingOrderWorker)
    failures = []
    worker._mark_failed = lambda **kwargs: failures.append(kwargs)

    worker._execute_live_order(order_id=17, order_row={}, payload={})

    assert failures == [
        {
            "order_id": 17,
            "error": "live_trading_disabled:telegram_supervised_approval_not_integrated",
        }
    ]


@pytest.mark.parametrize(
    ("module_name", "hook_name", "path", "method"),
    [
        ("app.routes.alpaca", "_require_alpaca_enabled", "/api/alpaca/order", "POST"),
        ("app.routes.ibkr", "_require_ibkr_enabled", "/api/ibkr/order/77", "DELETE"),
        (
            "app.routes.openapi_brokers",
            "_block_unsupervised_order_mutations",
            "/api/brokers/tiger/order",
            "POST",
        ),
        (
            "app.routes.openapi_brokers",
            "_block_unsupervised_order_mutations",
            "/api/brokers/forthright/close-position",
            "POST",
        ),
    ],
)
def test_broker_blueprints_reject_direct_live_mutations(
    monkeypatch, module_name, hook_name, path, method
):
    module = import_module(module_name)
    if module_name.endswith((".alpaca", ".ibkr")):
        monkeypatch.setattr(module, "is_trading_venue_enabled", lambda _broker: True)

    app = Flask(__name__)
    with app.test_request_context(path, method=method):
        response = getattr(module, hook_name)()

    assert response[1] == 423
    assert response[0].get_json()["error_hint"] == "telegram_approval_required"


@pytest.mark.parametrize(
    ("handler_name", "path", "payload"),
    [
        ("start_strategy", "/api/strategies/7/start", {}),
        ("stop_strategy", "/api/strategies/7/stop", {"close_positions": True}),
    ],
)
@pytest.mark.parametrize(
    "strategy_row",
    [
        {"id": 7, "execution_mode": "live"},
        {"id": 7, "trading_config": {"execution_mode": "live"}},
    ],
)
def test_live_strategy_start_and_user_requested_live_close_are_blocked(
    monkeypatch, handler_name, path, payload, strategy_row
):
    module = import_module("app.routes.strategy")
    monkeypatch.setattr(module, "_strategy", lambda _sid: strategy_row)

    app = Flask(__name__)
    with app.test_request_context(path, method="POST", json=payload):
        handler = inspect.unwrap(getattr(module, handler_name))
        response = handler(7)

    # The unwrapped Flask handler returns Flask's (response, status) tuple.
    assert response[1] == 423
    assert response[0].get_json()["msg"] == (
        "live_trading_disabled:telegram_supervised_approval_not_integrated"
    )


def test_quick_trade_live_mutation_handlers_are_blocked():
    from app.routes import quick_trade

    app = Flask(__name__)
    for handler_name in (
        "place_order",
        "close_position",
        "cancel_order",
        "set_position_protection",
    ):
        with app.test_request_context("/", method="POST", json={}):
            handler = inspect.unwrap(getattr(quick_trade, handler_name))
            response = handler({})

        assert response[1] == 423
        assert response[0].get_json()["error_hint"] == "telegram_approval_required"
