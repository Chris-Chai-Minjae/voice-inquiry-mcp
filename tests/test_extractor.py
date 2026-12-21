import pytest

from voice_inquiry_mcp.extractor import (
    extract_evidence,
    is_non_answer_reply,
    render_sms_receipt,
    veto_hold_text,
    veto_stock_text,
    veto_stock_transcript,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from judge_fakes import REAL_CALL_TURN, verdict


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Not in stock right now.", "negation"),
        ("No, it's not in stock.", "negation"),
        ("It's sold out.", "negation"),
        ("Can't confirm we have it in stock.", "negation"),
        ("I think we have it in stock.", "hedge"),
        ("Usually we have it in stock.", "hedge"),
        ("보통은 재고 있어요.", "hedge"),
        ("たぶん在庫あります。", "hedge"),
        ("在庫がないかもしれません。", "negation"),
        ("Zero in stock.", "zero_quantity"),
        ("We have none in stock.", "zero_quantity"),
        ("They have it in stock.", "third_party"),
        ("That store has it in stock.", "third_party"),
        ("It's in stock there.", "third_party"),
        ("You have it in stock.", "third_party"),
        ("그 가게에 재고 있어요.", "third_party"),
        ("在庫あります、あちらの店に。", "third_party"),
        ("Yes?", "question"),
        ("In stock? Hmm.", "question"),
        ("In stock... what was the item again", "question"),
        ("If I remember right, we have it in stock.", "hedge"),
        ("I'm not 100% sure, but we have it in stock.", "negation"),
        ("We have it in stock in two weeks.", "hedge"),
        ("We have it in stock, technically speaking.", "hedge"),
        ("Yes we have it in stock... not.", "negation"),
        ("We have it in stock. Never mind, we don't.", "negation"),
        ("재고 있어요. 아니 잠깐, 없네요.", "negation"),
        ("在庫あります。いや、ないですね。", "negation"),
    ],
)
def test_veto_stock_text_flags_downgrades(text: str, reason: str):
    decision = veto_stock_text(text)
    assert decision.vetoed is True
    assert decision.reason == reason


@pytest.mark.parametrize(
    "text",
    [
        "Yes, we have it in stock.",
        "Yes, we have them in stock right now.",
        "We have several pairs in stock.",
        "Yes, we do have it.",
        "We've got 'em in stock.",
        "Yep, they're in stock.",
        "Yes, it's in stock in your size.",
        "We have it in stock. We can't hold it though.",
        "It's in stock and we can hold one for you.",
        "I can't believe how busy it is today. Anyway, yes, we have it in stock.",
        "Don't worry. We have it in stock.",
        "No problem. We have it in stock.",
        "Not a problem at all. Yes, we have it.",
        "We have it in stock, no doubt about it.",
        "Nothing to worry about, we have it in stock.",
        "Hi there",
        "네, 트레일 슈즈 재고 있어요.",
        "네, 그 신발 재고 있어요.",
        "네, 재고 있습니다.",
        "네네, 있어요.",
        "재고 넉넉하게 있어요.",
        "네, 매장에 있어요.",
        "はい、トレイルシューズの在庫あります。",
        "はい、そちらの商品は在庫ございます。",
        "在庫あります。本日お持ち帰りいただけます。",
        "在庫ございます。いつでもどうぞ。",
        REAL_CALL_TURN,
    ],
)
def test_veto_stock_text_does_not_block_plain_confirms(text: str):
    assert veto_stock_text(text).vetoed is False


def test_veto_stock_transcript_checks_disclaimer_and_all_turns():
    assert veto_stock_text(REAL_CALL_TURN).vetoed is False
    turns = [
        TranscriptTurn(speaker="callee", text="Yes.", lang="en-US"),
        TranscriptTurn(speaker="callee", text="Actually no, it's sold out.", lang="en-US"),
    ]
    assert veto_stock_transcript(turns).vetoed is True


@pytest.mark.parametrize(
    "text",
    [
        "We'd hold it, but we're out.",
        "Yes, I can hold it, wait no, someone just bought it.",
        "Yes, we can hold it, it's the display one.",
        "We can hold it at our other store.",
        "Sure, as long as it's still here.",
        "Yes, we'll hold one when they come in.",
        "Yes I can hold it, the computer says we have one.",
        "Sure, but I can't promise it's still there.",
        "Yes. Wait, which shoe?",
        "보류는 가능한데 재고가 확실하지 않아요.",
        "お取り置きは可能ですが、入荷次第です。",
    ],
)
def test_veto_hold_text_flags_stock_negative_hold_answers(text: str):
    assert veto_hold_text(text).vetoed is True


@pytest.mark.parametrize(
    "text",
    [
        "Sure, I'll put one aside for you.",
        "Yes, I'll set one aside for two hours.",
        "Absolutely, I'll keep one behind the counter for you.",
        "Yeah, we can do that.",
        "No problem, I'll hold it.",
        "Yes, I'll put your name on it.",
        "No, we can't hold it.",
        "Sorry, we don't do holds.",
        "We don't hold items.",
        "We don't offer holds.",
        "네, 따로 빼 둘게요.",
        "네, 두 시간 동안 보관해 드릴게요.",
        "죄송하지만 보류는 안 돼요.",
        "はい、お取り置きしておきます。",
        "はい、二時間お取り置きいたします。",
        "お取り置きはできません。",
    ],
)
def test_veto_hold_text_allows_clear_holds_and_declines(text: str):
    assert veto_hold_text(text).vetoed is False


def test_extract_evidence_requires_classifier_and_applies_veto():
    turn = TranscriptTurn(speaker="callee", text="Yes, we have it in stock.", lang="en-US")
    blocked = extract_evidence([turn], caller_lang="en-US")
    assert blocked.status == InquiryStatus.UNCERTAIN
    assert blocked.follow_up_needed is True

    confirmed = extract_evidence(
        [turn],
        caller_lang="en-US",
        classifier=verdict(
            "confirmed", "not_asked", evidence_quote="Yes, we have it in stock."
        ),
    )
    assert confirmed.status == InquiryStatus.CONFIRMED
    assert confirmed.confidence >= 0.85

    hedged = TranscriptTurn(
        speaker="callee", text="I think we have it in stock.", lang="en-US"
    )
    downgraded = extract_evidence(
        [hedged], caller_lang="en-US", classifier=verdict("confirmed", "not_asked")
    )
    assert downgraded.status == InquiryStatus.UNCERTAIN


def test_extract_evidence_maps_classifier_denial_and_translates():
    turn = TranscriptTurn(
        speaker="callee", text="죄송합니다, 품절입니다.", lang="ko-KR"
    )
    out = extract_evidence(
        [turn],
        caller_lang="en-US",
        classifier=verdict("not_in_stock", "not_asked", evidence_quote="죄송합니다, 품절입니다."),
    )
    assert out.status == InquiryStatus.DENIED
    assert out.follow_up_needed is False
    assert out.translated_quote and "Out of stock" in out.translated_quote


def test_extract_evidence_ignores_a_hold_answer_when_checking_stock_veto():
    transcript = [
        TranscriptTurn(speaker="callee", text="Yes, we have it in stock.", lang="en-US"),
        TranscriptTurn(
            speaker="callee", text="Yes, we can hold one for two hours.", lang="en-US"
        ),
    ]
    out = extract_evidence(
        transcript,
        caller_lang="en-US",
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert out.status == InquiryStatus.CONFIRMED


def test_non_answer_reply_is_only_uncertain_greetings_or_questions():
    assert is_non_answer_reply("Hi there", InquiryStatus.UNCERTAIN) is True
    assert is_non_answer_reply("Yes?", InquiryStatus.UNCERTAIN) is True
    assert is_non_answer_reply("Hello?", InquiryStatus.UNCERTAIN) is True
    assert is_non_answer_reply("No stock.", InquiryStatus.DENIED) is False
    assert is_non_answer_reply("Yes, we have it in stock.", InquiryStatus.CONFIRMED) is False


def test_render_sms_receipt_contains_evidence_and_status():
    receipt = render_sms_receipt(
        target_name="Demo Store",
        target_number="+15550100",
        item="Trail Shoes",
        status=InquiryStatus.CONFIRMED,
        confidence=0.9,
        evidence_quote="Yes, we have it in stock.",
        etiquette_verified=True,
    )
    assert "Status: CONFIRMED (90%)" in receipt
    assert 'Evidence: "Yes, we have it in stock."' in receipt
    assert "Etiquette: VERIFIED" in receipt
