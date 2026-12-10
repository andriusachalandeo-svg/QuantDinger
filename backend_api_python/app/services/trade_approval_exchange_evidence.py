"""Conservative normalization of read-only exchange account and quote evidence.

Only explicit exchange-reported available collateral is accepted. Missing or
ambiguous fields remain unavailable; wallet equity is never treated as free
collateral. This module does not authorize or submit orders.
"""
from __future__ import annotations

import math
from typing import Any


def _finite_nonnegative(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _quote_asset(symbol: str) -> str:
    raw = str(symbol or "").strip().upper().replace("/", "").replace("-", "").replace("_", "")
    for asset in ("USDT", "USDC", "BUSD", "USD"):
        if raw.endswith(asset) and len(raw) > len(asset):
            return asset
    return ""


def normalize_free_collateral(
    exchange_id: str, account: Any, *, collateral_asset: str = "USDT"
) -> dict[str, Any]:
    """Return explicitly reported free collateral for the requested settlement asset.

    Supported fields are intentionally narrow. No total equity, wallet balance,
    or cross-margin total is substituted when a free/available field is absent.
    """
    exchange = str(exchange_id or "").strip().lower()
    asset = str(collateral_asset or "").strip().upper()
    rows: list[dict[str, Any]] = []
    candidates: tuple[str, ...] = ()

    if not isinstance(account, dict):
        return {"available": False, "reason": "account_payload_invalid"}

    if exchange == "binance":
        rows = account.get("assets") if isinstance(account.get("assets"), list) else []
        candidates = ("availableBalance",)
        asset_keys = ("asset",)
    elif exchange == "okx":
        data = account.get("data")
        first = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
        details = first.get("details") if isinstance(first.get("details"), list) else []
        rows = [row for row in details if isinstance(row, dict)]
        candidates = ("availEq",)
        asset_keys = ("ccy",)
    elif exchange == "bybit":
        result = account.get("result")
        wallets = result.get("list") if isinstance(result, dict) else []
        wallets = wallets if isinstance(wallets, list) else []
        rows = []
        for wallet in wallets:
            if not isinstance(wallet, dict):
                continue
            coins = wallet.get("coin")
            if isinstance(coins, list):
                rows.extend(row for row in coins if isinstance(row, dict))
        candidates = ("availableToWithdraw",)
        asset_keys = ("coin")
    elif exchange == "bitget":
        data = account.get("data")
        rows = data if isinstance(data, list) else []
        candidates = ("available", "availableBalance")
        asset_keys = ("coin", "coinName", "marginCoin")
    else:
        return {"available": False, "reason": "exchange_unsupported"}

    matching = [
        row for row in rows
        if any(str(row.get(key) or "").strip().upper() == asset for key in asset_keys)
    ]
    if len(matching) != 1:
        return {
            "available": False,
            "reason": "collateral_asset_missing_or_ambiguous",
            "asset": asset,
        }

    row = matching[0]
    for field in candidates:
        if field in row and row.get(field) not in (None, ""):
            amount = _finite_nonnegative(row.get(field))
            if amount is None:
                return {"available": False, "reason": "collateral_value_invalid", "asset": asset}
            return {
                "available": True,
                "asset": asset,
                "amount": amount,
                "source_field": field,
            }
    return {
        "available": False,
        "reason": "explicit_free_collateral_field_unavailable",
        "asset": asset,
    }


def normalize_quote_evidence(exchange_id: str, quote: Any, *, observed_at: float) -> dict[str, Any]:
    """Normalize real bid/ask and exchange timestamp without inventing freshness."""
    exchange = str(exchange_id or "").strip().lower()
    if not isinstance(quote, dict):
        return {"available": False, "reason": "quote_payload_invalid"}

    fields = {
        "binance": ("bid", "ask", ("time", "timestamp", "E")),
        "okx": ("bidPx", "askPx", ("ts",)),
        "bybit": ("bid1Price", "ask1Price", ("time", "ts")),
        "bitget": ("bid", "ask", ("timestamp", "ts")),
    }
    spec = fields.get(exchange)
    if spec is None:
        return {"available": False, "reason": "exchange_unsupported"}
    bid_key, ask_key, timestamp_keys = spec
    bid = _finite_nonnegative(quote.get(bid_key))
    ask = _finite_nonnegative(quote.get(ask_key))
    if bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
        return {"available": False, "reason": "order_book_invalid"}

    timestamp = None
    timestamp_source = None
    for key in timestamp_keys:
        raw = quote.get(key)
        if raw not in (None, ""):
            parsed = _finite_nonnegative(raw)
            if parsed is not None and parsed > 0:
                timestamp = parsed / 1000.0 if parsed > 10_000_000_000 else parsed
                timestamp_source = key
                break

    return {
        "available": True,
        "bid": bid,
        "ask": ask,
        "mid": (bid + ask) / 2.0,
        "spread_bps": ((ask - bid) / ((ask + bid) / 2.0)) * 10000.0,
        "quote_timestamp": timestamp,
        "quote_timestamp_source": timestamp_source,
        "observed_at": float(observed_at),
        "freshness_verifiable": timestamp is not None,
    }


def normalize_readonly_evidence(
    exchange_id: str, account: Any, quote: Any, *, symbol: str, observed_at: float
) -> dict[str, Any]:
    """Build a sanitized read-only evidence summary; never grants execution."""
    asset = _quote_asset(symbol)
    collateral = normalize_free_collateral(exchange_id, account, collateral_asset=asset or "USDT")
    normalized_quote = normalize_quote_evidence(exchange_id, quote, observed_at=observed_at)
    return {
        "collateral": collateral,
        "quote": normalized_quote,
        "market_status": "unknown",
        "account_permission": "unknown",
        "kill_switch_active": "unknown",
        "execution_authorized": False,
    }
