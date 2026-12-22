"""Tests for receipt rendering, quote extraction and language helpers."""

import pytest

from voice_inquiry_mcp.extractor import (
    extraction_from_gate_outcome,
    normalize_lang_code,
    render_sms_receipt,
    transcript_language,
)
from voice_inquiry_mcp.judge_realtime import evaluate_stock_answer
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn


def test_render_sms_receipt_includes_status_quote_ivr_and_etiquette():
    text = render_sms_receipt(
        target_name="Demo Store",
        target_number="+15550100",
        item="Trail Shoes",
        status=InquiryStatus.CONFIRMED,
        confidence=0.9,
        evidence_quote="Yes, we have them in stock.",
        etiquette_verified=True,
        dry_run=True,
    )
    assert "[DRY-RUN]" in text
    assert "CONFIRMED (90%)" in text
    assert 'Evidence: "Yes, we have them in stock."' in text
    assert "Etiquette: VERIFIED" in text


def test_language_helpers_normalize_and_pick_last_callee_turn():
    assert normalize_lang_code("ko") == "ko-KR"
    assert normalize_lang_code("ja") == "ja-JP"
    assert normalize_lang_code("en") == "en-US"
    assert normalize_lang_code("fr", "ko-KR") == "ko-KR"
    assert normalize_lang_code("", "en-US") == "en-US"
    transcript = [
        TranscriptTurn(speaker="ivr", text="Press 1", lang="ko-KR"),
        TranscriptTurn(speaker="callee", text="네, 재고 있어요.", lang="ko-KR"),
        TranscriptTurn(speaker="agent", text="Thank you", lang="en-US"),
    ]
    assert transcript_language(transcript, default="en-US") == "ko-KR"
    assert transcript_language([], default="ja-JP") == "ja-JP"


@pytest.mark.parametrize(
    "stock,hold,status,prefix",
    [
        ("confirmed", "agreed", InquiryStatus.CONFIRMED, "[In stock"),
        ("not_in_stock", "not_asked", InquiryStatus.DENIED, "[Out of stock"),
        ("uncertain", "unclear", InquiryStatus.UNCERTAIN, "[Uncertain"),
    ],
)
def test_extraction_from_gate_outcome_maps_status_and_translates(
    stock, hold, status, prefix
):
    turn = TranscriptTurn(
        speaker="callee", text="죄송합니다, 품절입니다.", lang="ko-KR"
    )
    decision = evaluate_stock_answer(
        [turn],
        stock=stock,
        hold=hold,
        evidence_quote=turn.text,
        reason="test",
        caller_lang="en-US",
        allow_hold_question=False,
    )
    out = extraction_from_gate_outcome(decision, [turn], caller_lang="en-US")
    assert out.status == status
    assert out.translated_quote is not None
    assert out.translated_quote.startswith(prefix)
    assert out.follow_up_needed is (status == InquiryStatus.UNCERTAIN)

    empty = extraction_from_gate_outcome(decision, [], caller_lang="en-US")
    assert empty.status == InquiryStatus.UNCERTAIN
    assert empty.evidence_quote is None


def test_extraction_requires_callee_turn():
    turn = TranscriptTurn(speaker="agent", text="Yes, we have it.", lang="en-US")
    decision = evaluate_stock_answer(
        [turn],
        stock="confirmed",
        hold="agreed",
        evidence_quote="Yes, we have it.",
        reason="agent quote",
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    out = extraction_from_gate_outcome(decision, [turn], caller_lang="en-US")
    assert out.status == InquiryStatus.UNCERTAIN
    assert out.evidence_quote is None
