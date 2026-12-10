"""Fail-closed guard for live order mutations until supervised approval is wired.

This is intentionally a hard stop, not an approval bypass or an environment
flag. The Telegram proposal/decision service currently records decisions only;
no execution worker consumes an approved proposal yet.
"""

from __future__ import annotations

from app.services.live_trading.base import LiveTradingError


def require_supervised_live_approval() -> None:
    """Reject every live submission until the complete approval-to-risk path exists."""
    raise LiveTradingError(
        "live_trading_disabled:telegram_supervised_approval_not_integrated"
    )


def is_live_order_mutation_request(method: str, path: str) -> bool:
    """Identify direct broker HTTP order mutations; read-only endpoints stay available."""
    verb = str(method or "").strip().upper()
    route = "/" + str(path or "").strip().lower().strip("/")
    if verb == "POST" and (
        route.endswith("/order")
        or route.endswith("/close-position")
    ):
        return True
    if verb == "DELETE" and "/order/" in route:
        return True
    return False
