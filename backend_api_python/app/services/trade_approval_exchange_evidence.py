"""Conservative normalization of read-only exchange account and quote evidence.

Only Binance Futures' explicit per-asset availableBalance is currently accepted
as free collateral. Other adapters expose fields whose account/product semantics
are not yet proven equivalent; those remain unavailable (fail-closed).
This module never authorizes or submits orders.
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
    """Return free collateral only when its exchange/product semantics are verified."""
    exchange = str(exchange_id or "").strip().lower()
    asset = str(collateral_asset or "").strip().upper()
    if not isinstance(account, dict):
        return {"available": False, "reason": "account_payload_invalid"}

    # Binance USD-M Futures account assets report availableBalance per asset.
    if exchange != "binance":
        if exchange in {"okx", "bybit", "bitget"}:
            return {
                "available": False,
                "reason": "exchange_free_collateral_semantics_not_verified",
                "asset": asset,
            }
        return {"available": False, "reason": "exchange_unsupported"}

    rows = account.get("assets")
    if not isinstance(rows, list):
        return {"available": False, "reason": "account_assets_unavailable", "asset": asset}
    matching = [
        row for row in rows
        if isinstance(row, dict) and str(row.get("asset") or "").strip().upper() == asset
    ]
    if len(matching) != 1:
        return {
            "available": False,
            "reason": "collateral_asset_missing_or_ambiguous",
            "asset": asset,
        }

    row = matching[0]
    raw_amount = row.get("availableBalance")
    if raw_amount in (None, ""):
        return {
            "available": False,
            "reason": "explicit_free_collateral_field_unavailable",
            "asset": asset,
        }
    amount = _finite_nonnegative(raw_amount)
    if amount is None:
        return {"available": False, "reason": "collateral_value_invalid", "asset": asset}
    return {
        "available": True,
        "asset": asset,
        "amount": amount,
        "source_field": "availableBalance",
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
