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
