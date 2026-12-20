import pytest

from voice_inquiry_mcp.extractor import extract_evidence
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("Maybe next Tuesday we'll get a shipment.", "en-US"),
        ("아마 오후엔 있을 수도 있어요.", "ko-KR"),
        ("確認してみます。", "ja-JP"),
        ("잘 안 들렸어요. 다시 말씀해 주세요.", "ko-KR"),
        ("여기는 품절인데 본점은 있음.", "ko-KR"),
        ("I'm not sure, let me check later.", "en-US"),
        ("Not in stock right now.", "en-US"),
        ("No, it's not in stock.", "en-US"),
        ("Can't confirm we have it in stock.", "en-US"),
        ("I think we have it in stock.", "en-US"),
        ("Usually we have it in stock.", "en-US"),
        ("보통은 재고 있어요.", "ko-KR"),
        ("たぶん在庫あります。", "ja-JP"),
        ("在庫がないかもしれません。", "ja-JP"),
    ],
)
def test_ambiguous_replies_always_resolve_to_uncertain(text: str, lang: str):
    turns = [TranscriptTurn(speaker="callee", text=text, lang=lang)]
    out = extract_evidence(turns, caller_lang="en-US")
    assert out.status == InquiryStatus.UNCERTAIN
    assert out.follow_up_needed is True
    assert out.evidence_quote == text


def test_clear_confirmed_and_denied():
    c = extract_evidence(
        [TranscriptTurn(speaker="callee", text="Yes, we have it in stock now.", lang="en-US")]
    )
    assert c.status == InquiryStatus.CONFIRMED
    assert c.confidence >= 0.85
    assert c.follow_up_needed is False

    d = extract_evidence(
        [TranscriptTurn(speaker="callee", text="죄송합니다, 품절입니다.", lang="ko-KR")],
        caller_lang="en-US",
    )
    assert d.status == InquiryStatus.DENIED
    assert d.follow_up_needed is False
    assert d.translated_quote and "Out of stock" in d.translated_quote


_REAL_CALL_TURN = (
    "I'm-- Oh, um, hi. Just, you know, calling on behalf of Bindlebutt as an AI assistant. "
    "I should mention this is strictly a test simulation, not a real store inquiry. "
    "But, um, for this test, yes, we have it in stock and ready for pickup today"
)


@pytest.mark.parametrize(
    "text",
    [
        "Yes",
        "Yes, we have it.",
        "Yes, we have it in stock and ready for pickup today.",
        "Yes, we have it in stock now.",
        _REAL_CALL_TURN,
    ],
)
def test_clear_yes_is_confirmed(text: str):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang="en-US")],
        caller_lang="en-US",
    )
    assert out.status == InquiryStatus.CONFIRMED
    assert out.confidence >= 0.85
    assert out.follow_up_needed is False
    assert out.evidence_quote == text


def test_real_call_turn_clear_yes_ignores_unrelated_negation_sentence():
    turn = TranscriptTurn(speaker="callee", text=_REAL_CALL_TURN, lang="en-US")
    out = extract_evidence([turn], caller_lang="en-US")
    assert out.status == InquiryStatus.CONFIRMED
    assert out.confidence == 0.90
    assert out.follow_up_needed is False
    assert "not a real store inquiry" in out.evidence_quote
    assert "yes, we have it in stock" in out.evidence_quote.lower()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Yes, I think we have it in stock.", InquiryStatus.UNCERTAIN),
        ("Maybe we have it in stock next Tuesday.", InquiryStatus.UNCERTAIN),
        ("Sorry, that item is sold out.", InquiryStatus.DENIED),
        ("No, we don't have it; it's sold out.", InquiryStatus.DENIED),
    ],
)
def test_hedge_and_clear_no_keep_honesty_rule(text: str, expected: InquiryStatus):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang="en-US")],
        caller_lang="en-US",
    )
    assert out.status == expected
    assert out.evidence_quote == text
