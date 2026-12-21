import pytest

from voice_inquiry_mcp.extractor import extract_evidence
from voice_inquiry_mcp.judge_line import JudgeLineConfig, JudgeLineGuard
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from judge_fakes import verdict


def test_korean_ack_plus_denial_is_denied_and_short_an_is_negation():
    denied = extract_evidence(
        [TranscriptTurn(speaker="callee", text="네, 없어요.", lang="ko-KR")],
        caller_lang="ko-KR",
        classifier=verdict("not_in_stock", "not_asked", evidence_quote="네, 없어요."),
    )
    assert denied.status == InquiryStatus.DENIED
    negated = extract_evidence(
        [TranscriptTurn(speaker="callee", text="재고 있어요. 안 돼요.", lang="ko-KR")],
        caller_lang="ko-KR",
        classifier=verdict("confirmed", "agreed", evidence_quote="재고 있어요."),
    )
    assert negated.status == InquiryStatus.UNCERTAIN


@pytest.mark.parametrize(
    "text,lang,caller_lang,classifier,status,prefix",
    [
        (
            "Yes, it's not here.",
            "en-US",
            "ko-KR",
            verdict("confirmed", "not_asked"),
            InquiryStatus.UNCERTAIN,
            "[Uncertain",
        ),
        (
            "はい、在庫はないです。",
            "ja-JP",
            "en-US",
            verdict("not_in_stock", "not_asked", evidence_quote="はい、在庫はないです。"),
            InquiryStatus.DENIED,
            "[Out of stock",
        ),
        (
            "죄송합니다, 품절입니다.",
            "ko-KR",
            "en-US",
            verdict("not_in_stock", "not_asked", evidence_quote="죄송합니다, 품절입니다."),
            InquiryStatus.DENIED,
            "[Out of stock",
        ),
        (
            "Yes, we have it in stock.",
            "en-US",
            "ko-KR",
            verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
            InquiryStatus.CONFIRMED,
            "[In stock",
        ),
    ],
)
def test_translated_quote_label_matches_status(
    text, lang, caller_lang, classifier, status, prefix
):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang=lang)],
        caller_lang=caller_lang,
        classifier=classifier,
    )
    assert out.status == status
    assert out.translated_quote is not None
    assert out.translated_quote.startswith(prefix)


def test_caller_hash_is_salted():
    guard = JudgeLineGuard(
        JudgeLineConfig(ledger_salt="test-salt"),
        clock=lambda: 1_700_000_000.0,
    )
    first = guard.caller_hash("+15550101")
    second = guard.caller_hash("+18850102")
    assert len(first) == 64
    assert "15550101" not in first
    assert first != second
    assert first != JudgeLineGuard(
        JudgeLineConfig(ledger_salt="other-salt"),
        clock=lambda: 1_700_000_000.0,
    ).caller_hash("+15550101")
