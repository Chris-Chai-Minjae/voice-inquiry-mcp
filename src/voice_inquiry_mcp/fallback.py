"""Killer Feature 3: Auto-Fallback Multi-Store Comparison."""

from __future__ import annotations

from typing import Callable

from voice_inquiry_mcp.models import (
    CallResult,
    ComparisonResult,
    InquiryStatus,
    StoreTarget,
)
from voice_inquiry_mcp.safety import PreDialGuard
from voice_inquiry_mcp.sandbox import run_sandbox_call


def check_inventory_fallback(
    targets: list[StoreTarget],
    item: str,
    *,
    caller_lang: str = "en-US",
    dry_run: bool = True,
    guard: PreDialGuard | None = None,
    call_fn: Callable[[StoreTarget, str, str, bool], CallResult] | None = None,
) -> ComparisonResult:
    """Sequentially call candidate stores until one returns `confirmed`.

    Rules:
    - Advances automatically on `denied`, SIP errors (e.g. SIP 480), timeout, no-answer.
    - NEVER treats `uncertain` as `confirmed`; records it and continues checking.
    - Returns structured JSON comparison + concise SMS Proof Receipt.
    """
    safety_guard = guard or PreDialGuard()
    attempts: list[CallResult] = []
    winner: CallResult | None = None
    has_uncertain = False

    for target in targets:
        if call_fn is not None:
            result = call_fn(target, item, caller_lang, dry_run)
        else:
            result = run_sandbox_call(
                target_number=target.phone_number,
                target_name=target.name,
                item=item,
                lang=target.lang,
                caller_lang=caller_lang,
                country=target.country,
                outcome=target.mock_outcome or "uncertain",
                custom_reply=target.mock_reply,
                ivr_mode=target.ivr_mode,
                preset_digits=target.preset_digits,
                dry_run=dry_run,
                guard=safety_guard,
            )
        attempts.append(result)

        if result.status == InquiryStatus.CONFIRMED:
            winner = result
            break
        if result.status == InquiryStatus.UNCERTAIN:
            has_uncertain = True

    if winner is not None:
        overall = InquiryStatus.CONFIRMED
        summary = (
            f"Confirmed at {winner.target_name} ({winner.target_number}) "
            f"after {len(attempts)} attempt(s)."
        )
    elif has_uncertain:
        overall = InquiryStatus.UNCERTAIN
        summary = (
            f"No confirmed stock across {len(attempts)} store(s); "
            "at least one result is uncertain and requires follow-up."
        )
    else:
        overall = InquiryStatus.DENIED
        summary = f"All {len(attempts)} store(s) confirmed out of stock."

    tag = "[DRY-RUN] " if dry_run else ""
    lines = [
        f"{tag}Multi-Store Check: {item}",
        f"Overall: {overall.value.upper()} ({len(attempts)}/{len(targets)} called)",
    ]
    for idx, att in enumerate(attempts, start=1):
        detail = (
            f"SIP {att.sip_status}"
            if att.sip_status and att.sip_status != 200
            else att.status.value.upper()
        )
        lines.append(f"{idx}. {att.target_name or att.target_number}: {detail}")
    if winner is not None:
        lines.append(f"Winner: {winner.target_name} ({winner.target_number})")
    receipt = "\n".join(lines)

    return ComparisonResult(
        item=item,
        caller_lang=caller_lang,
        dry_run=dry_run,
        winner=winner.target_name if winner else None,
        winner_number=winner.target_number if winner else None,
        overall_status=overall,
        attempts=attempts,
        summary=summary,
        sms_receipt=receipt,
    )
