"""Veto-layer regression tests for disclaimer, hyphenation and recall edge cases."""

from __future__ import annotations

import pytest

from voice_inquiry_mcp.extractor import extract_evidence, veto_stock_text
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from judge_fakes import REAL_CALL_TURN, verdict


@pytest.mark.parametrize(
    "text",
    [
        "I can't believe how busy it is today. Anyway, yes, we have it in stock.",
        "Not a problem at all. Yes, we have it.",
        "We have it in stock. No need to wait.",
        "We have it in stock, no doubt about it.",
        "Nothing to worry about, we have it in stock.",
        "在庫ございます。いつでもどうぞ。",
        REAL_CALL_TURN,
        "We have it in stock. We can't hold it though.",
        "It's in stock and we can hold one for you.",
    ],
)
def test_disclaimer_and_idiomatic_negation_do_not_veto_positive_answers(text):
    assert veto_stock_text(text).vetoed is False
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang="en-US")],
        caller_lang="en-US",
        classifier=verdict("confirmed", "not_asked", evidence_quote=text),
    )
    assert out.status == InquiryStatus.CONFIRMED, (text, out)


@pytest.mark.parametrize(
    "text",
    [
        "Yes, we have it in stock and ready for pick-up today.",
        "Yes, we have it in-stock and ready for pick up today.",
        "We have it in-stock right now.",
        "We have Trail-Shoes in stock and ready for pickup today.",
    ],
)
def test_asr_hyphenation_keeps_clean_confirms(text):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang="en-US")],
        caller_lang="en-US",
        classifier=verdict("confirmed", "not_asked", evidence_quote=text),
    )
    assert out.status.value == "confirmed", (text, out)
