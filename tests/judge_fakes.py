"""Shared test helpers for realtime tool answers."""

from __future__ import annotations

REAL_CALL_TURN = (
    "I'm-- Oh, um, hi. Just, you know, calling on behalf of Bindlebutt as an AI assistant. "
    "I should mention this is strictly a test simulation, not a real store inquiry. "
    "But, um, for this test, yes, we have it in stock and ready for pickup today"
)


def tool_answer(
    stock: str = "confirmed",
    hold: str = "not_asked",
    *,
    evidence_quote: str = "",
    reason: str = "recorded",
) -> dict[str, str]:
    return {
        "stock": stock,
        "hold": hold,
        "evidence_quote": evidence_quote,
        "reason": reason,
    }
