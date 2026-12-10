"""Read-only exchange evidence probe for Telegram-approved proposals.

This module only invokes account, position and market-data reads. It never
submits, modifies or cancels orders. Its observations are diagnostic and are
not sufficient to authorize execution.
"""
from __future__ import annotations

import time
from typing import Any

from app.services.quick_trade.credentials import load_credential
from app.services.live_trading.factory import create_client
from app.services.trade_approval_exchange_evidence import normalize_readonly_evidence


_SUPPORTED = {"binance", "okx", "bybit", "bitget"}


def _read_account(client: Any, exchange_id: str) -> Any:
    methods = {
        "binance": ("get_account",),
        "okx": ("get_balance",),
        "bybit": ("get_wallet_balance",),
        "bitget": ("get_accounts",),
    }[exchange_id]
    for name in methods:
        method = getattr(client, name, None)
        if callable(method):
            return method()
    raise RuntimeError("read_only_account_endpoint_unavailable")


def _account_response_ok(account: Any, exchange_id: str) -> bool:
    """Accept only a successful, structurally valid exchange account response."""
    if not isinstance(account, dict):
        return False

    if exchange_id == "binance":
        # Binance Futures account information is a direct object, not an
        # {code, data} envelope. Error payloads may contain a negative code.
        code = account.get("code")
        if code not in (None, "", 0, "0"):
            try:
                if int(code) < 0:
                    return False
            except (TypeError, ValueError, OverflowError):
                return False
        return isinstance(account.get("assets"), list)

    if exchange_id == "okx":
        return str(account.get("code") or "") == "0" and isinstance(account.get("data"), list)

    if exchange_id == "bybit":
        try:
            ret_code = int(account.get("retCode", -1))
        except (TypeError, ValueError, OverflowError):
            return False
        result = account.get("result")
        return ret_code == 0 and isinstance(result, dict) and isinstance(result.get("list"), list)

    if exchange_id == "bitget":
        code = str(account.get("code") or "")
        data = account.get("data")
        return code in ("00000", "0") and isinstance(data, list)

    return False


def _positions_response_ok(positions: Any, exchange_id: str) -> bool:
    """Validate the adapter's normalized positions response, including API envelopes."""
    if exchange_id == "binance":
        return isinstance(positions, list) and all(isinstance(row, dict) for row in positions)
    if not isinstance(positions, dict):
        return False
    if exchange_id == "okx":
        data = positions.get("data")
        return str(positions.get("code") or "") == "0" and isinstance(data, list) and all(
            isinstance(row, dict) for row in data
        )
    if exchange_id == "bybit":
        try:
            ret_code = int(positions.get("retCode", -1))
        except (TypeError, ValueError, OverflowError):
            return False
        result = positions.get("result")
        return ret_code == 0 and isinstance(result, dict) and isinstance(result.get("list"), list) and all(
            isinstance(row, dict) for row in result["list"]
        )
    if exchange_id == "bitget":
        data = positions.get("data")
        return str(positions.get("code") or "") in ("00000", "0") and isinstance(data, list) and all(
            isinstance(row, dict) for row in data
        )
    return False


def _quote_response_ok(quote: Any, exchange_id: str) -> bool:
    """Reject error envelopes and empty/malformed ticker payloads."""
    if not isinstance(quote, dict) or not quote:
        return False
    if exchange_id == "okx" and quote.get("code") not in (None, "", "0", 0):
        return False
    if exchange_id == "bybit":
        try:
            if int(quote.get("retCode", 0)) != 0:
                return False
        except (TypeError, ValueError, OverflowError):
            return False
    if exchange_id == "bitget" and quote.get("code") not in (None, "", "00000", "0", 0):
        return False
    price_keys = {
        "binance": ("bid", "ask", "last", "price", "close"),
        "okx": ("bidPx", "askPx", "last", "lastPx"),
        "bybit": ("bid1Price", "ask1Price", "last", "price", "lastPrice"),
        "bitget": ("bid", "ask", "last", "price", "close"),
    }.get(exchange_id, ())
    return any(_positive_price(quote.get(key)) for key in price_keys)


def _read_positions(client: Any, exchange_id: str) -> Any:
    method = getattr(client, "get_positions", None)
    if not callable(method):
        raise RuntimeError("read_only_positions_endpoint_unavailable")
    if exchange_id == "okx":
        return method(inst_type="SWAP")
    if exchange_id == "bitget":
        return method(product_type="USDT-FUTURES")
    if exchange_id == "bybit":
        return method(settle_coin="USDT")
    return method()


def _read_quote(client: Any, exchange_id: str, market_type: str, symbol: str) -> Any:
    method = getattr(client, "get_ticker", None)
    if not callable(method):
        raise RuntimeError("read_only_quote_endpoint_unavailable")
    if exchange_id == "okx":
        return method(symbol=symbol, market_type=market_type)
    return method(symbol=symbol)


def _positive_price(value: Any) -> bool:
    try:
        number = float(str(value).replace(",", "").strip())
        return number > 0 and number < float("inf")
    except (TypeError, ValueError, OverflowError):
        return False


def _has_top_of_book(quote: Any, exchange_id: str) -> bool:
    if not isinstance(quote, dict):
        return False
    fields = {
        "binance": ("bid", "ask"),
        "okx": ("bidPx", "askPx"),
        "bybit": ("bid1Price", "ask1Price"),
        "bitget": ("bid", "ask"),
    }.get(exchange_id)
    if not fields:
        return False
    bid, ask = (quote.get(key) for key in fields)
    return _positive_price(bid) and _positive_price(ask)


def collect_readonly_exchange_probe(
    *, user_id: int, credential_id: int, market_type: str, symbol: str
) -> dict[str, Any]:
    """Probe private account/positions and public quote endpoints server-side."""
    result: dict[str, Any] = {
        "status": "unavailable",
        "observed_at": time.time(),
        "account_read_ok": False,
        "positions_read_ok": False,
        "quote_read_ok": False,
        "top_of_book_read_ok": False,
        "execution_authorized": False,
    }
    config = load_credential(int(credential_id), int(user_id))
    if not isinstance(config, dict) or not config:
        result["reason"] = "credential_unavailable"
        return result

    exchange_id = str(config.get("exchange_id") or "").strip().lower()
    result["exchange_id"] = exchange_id
    result["market_type"] = str(market_type or "").strip().lower()
    if exchange_id not in _SUPPORTED:
        result["reason"] = "exchange_not_supported_by_readonly_probe"
        return result
    if result["market_type"] != "swap" or not str(symbol or "").strip():
        result["reason"] = "probe_currently_supports_swap_markets_only_or_symbol_missing"
        return result

    client = None
    account = None
    quote = None
    failures = []
    try:
        client = create_client(config, market_type=result["market_type"], user_id=int(user_id))
        try:
            account = _read_account(client, exchange_id)
            result["account_read_ok"] = _account_response_ok(account, exchange_id)
            if not result["account_read_ok"]:
                failures.append("account_response_invalid_or_unsuccessful")
        except Exception:
            failures.append("account_read_failed")
        try:
            positions = _read_positions(client, exchange_id)
            result["positions_read_ok"] = _positions_response_ok(positions, exchange_id)
            if not result["positions_read_ok"]:
                failures.append("positions_response_invalid_or_unsuccessful")
        except Exception:
            failures.append("positions_read_failed")
        try:
            quote = _read_quote(client, exchange_id, result["market_type"], str(symbol).strip())
            result["quote_read_ok"] = _quote_response_ok(quote, exchange_id)
            result["top_of_book_read_ok"] = _has_top_of_book(quote, exchange_id)
            if not result["quote_read_ok"]:
                failures.append("quote_response_invalid_or_unsuccessful")
            elif not result["top_of_book_read_ok"]:
                failures.append("top_of_book_unavailable")
        except Exception:
            failures.append("quote_read_failed")
    except Exception:
        failures.append("client_creation_failed")
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                failures.append("client_close_failed")

    result["exchange_evidence"] = normalize_readonly_evidence(
        exchange_id,
        account,
        quote,
        symbol=str(symbol).strip(),
        observed_at=float(result["observed_at"]),
    )
    collateral = result["exchange_evidence"]["collateral"]
    quote_evidence = result["exchange_evidence"]["quote"]
    result["free_collateral_read_ok"] = bool(collateral.get("available"))
    result["quote_freshness_verifiable"] = bool(quote_evidence.get("freshness_verifiable"))
    if not result["free_collateral_read_ok"]:
        failures.append(str(collateral.get("reason") or "free_collateral_unavailable"))
    if not result["quote_freshness_verifiable"]:
        failures.append("quote_exchange_timestamp_unavailable")

    result["status"] = (
        "read_only_probe_complete"
        if (
            result["account_read_ok"]
            and result["positions_read_ok"]
            and result["quote_read_ok"]
            and result["top_of_book_read_ok"]
            and result["free_collateral_read_ok"]
            and result["quote_freshness_verifiable"]
        )
        else "incomplete"
    )
    if failures:
        result["failures"] = failures
    result["execution_authorized"] = False
    return result
