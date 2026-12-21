"""Hold-turn stock re-check regression tests (Table D hold answers)."""

from __future__ import annotations

import pytest

from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.judge_realtime import RealtimeJudgeGate
from voice_inquiry_mcp.models import InquiryStatus
from judge_fakes import verdict


@pytest.mark.parametrize(
    "hold_answer",
    [
        "We'd hold it, but we're out.",
        "I could hold one if we had any.",
        "I can hold one if it comes in tomorrow.",
        "Yes, I can hold it, wait no, someone just bought it.",
        "We can hold one, but actually I'm not sure we have it.",
        "We can hold the last one, oh never mind it's gone.",
        "Okay but it's damaged, I can hold it though.",
        "Sure I'll hold it, assuming it's still back there.",
        "お取り置きできますが、在庫がないかもしれません。",
        "네 보류 가능한데 사실 지금 매장엔 없을 수도 있어요.",
    ],
)
def test_hold_turn_retractions_and_doubts_never_confirm(hold_answer):
    gate = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        caller_lang="en-US",
    )
    gate.record_callee_turn("Yes, we have it in stock.", language="en-US")
    first = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    assert first.needs_hold_question is True
    gate.record_callee_turn(hold_answer, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN, (hold_answer, decision)
    assert decision.hold is None
