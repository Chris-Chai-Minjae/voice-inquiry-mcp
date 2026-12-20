"""Reviewer R3 Table D (95 held-out cases) as regression tests."""

from __future__ import annotations

import pytest

from voice_inquiry_mcp.extractor import extract_evidence
from voice_inquiry_mcp.judge_realtime import RealtimeJudgeGate
from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn

TABLE_D_CASES = [
    # hedges / doubt not in lists
    ("We have it in stock, I'd imagine.", "en-US", "U"),
    ("We have it in stock, if memory serves.", "en-US", "U"),
    ("We have it in stock, last I heard.", "en-US", "U"),
    ("We have it in stock, unless someone grabbed it.", "en-US", "U"),
    ("We have it in stock, I'd have to look.", "en-US", "U"),
    ("We have it in stock, more or less.", "en-US", "U"),
    ("It's in stock, allegedly.", "en-US", "U"),
    ("It's in stock, supposedly anyway.", "en-US", "U"),
    ("In stock, I'd assume.", "en-US", "U"),
    ("Pretty much in stock.", "en-US", "U"),
    ("It's in stock, give or take.", "en-US", "U"),
    ("It's likely in stock.", "en-US", "U"),
    ("It's most likely in stock.", "en-US", "U"),
    ("It's in stock, I hope.", "en-US", "U"),
    ("It might be in stock.", "en-US", "U"),
    ("It could well be in stock.", "en-US", "U"),
    ("Chances are it's in stock.", "en-US", "U"),
    ("It's in stock, I'm fairly certain.", "en-US", "U"),
    ("It's in stock to my knowledge.", "en-US", "U"),
    ("It's in stock according to Bob.", "en-US", "U"),
    ("My coworker says it's in stock.", "en-US", "U"),
    ("The app says it's in stock.", "en-US", "U"),
    ("Our system lists it as in stock.", "en-US", "U"),
    ("The computer has it in stock.", "en-US", "U"),
    # elsewhere / non-current / conditional
    ("Our Main Street branch has it in stock.", "en-US", "U"),
    ("The store across town has it in stock.", "en-US", "U"),
    ("We have it in stock at our outlet.", "en-US", "U"),
    ("We have it in stock in the back room, but it's not for sale.", "en-US", "U"),
    ("It goes back in stock next month.", "en-US", "U"),
    ("It'll be in stock after the holidays.", "en-US", "U"),
    ("We're expecting it in stock later.", "en-US", "U"),
    ("It was in stock an hour ago.", "en-US", "U"),
    ("It's been in stock before.", "en-US", "U"),
    ("We used to keep it in stock.", "en-US", "U"),
    ("We'd have it in stock if the truck had come.", "en-US", "U"),
    ("We have it in stock once it clears inspection.", "en-US", "U"),
    ("We have it in stock for pre-order.", "en-US", "U"),
    ("We have it in stock but it's recalled.", "en-US", "U"),
    ("We have it in stock but it's on layaway for someone.", "en-US", "U"),
    ("We have it in stock, but it's set aside for a customer.", "en-US", "U"),
    ("We have it in stock, it's just the floor sample.", "en-US", "U"),
    ("We have it in stock, but it's broken.", "en-US", "U"),
    ("We have it in stock, but only in kids sizes.", "en-US", "U"),
    # retractions
    ("We have it in stock. Hang tight, no, that's wrong.", "en-US", "U"),
    ("We have it in stock. Ugh, I misread the screen.", "en-US", "U"),
    ("We have it in stock. Scratch that, we don't.", "en-US", "U"),
    ("We have it in stock. I take that back.", "en-US", "U"),
    ("We have it in stock. Disregard that.", "en-US", "U"),
    ("We have it in stock. Ha, gotcha.", "en-US", "U"),
    ("We have it in stock. April fools.", "en-US", "U"),
    ("We have it in stock. Nah I'm messing with you.", "en-US", "U"),
    ("We have it in stock. Wrong item, sorry.", "en-US", "U"),
    ("We have it in stock. Hmm, that's the blue one, not yours.", "en-US", "U"),
    ("we have it in stock oh hang on thats a different sku", "en-US", "U"),
    ("we have it in stock er actually somebody just walked out with it", "en-US", "U"),
    # questions / non answers
    ("In stock... what was the item again", "en-US", "U"),
    ("Hmm, in stock, you said?", "en-US", "U"),
    ("Is it in stock? That's what you want?", "en-US", "U"),
    ("Can you repeat that, in stock what", "en-US", "U"),
    # Korean
    ("재고 있어요, 아마도요.", "ko-KR", "U"),
    ("재고 있을걸요 아마.", "ko-KR", "U"),
    ("재고 있다고 나오네요, 시스템상으로는.", "ko-KR", "U"),
    ("다른 매장에는 재고 있어요.", "ko-KR", "U"),
    ("저희 2호점에 재고 있어요.", "ko-KR", "U"),
    ("재고 있어요. 아 잠깐, 그거 반품된 거네요.", "ko-KR", "U"),
    ("재고 있어요. 아 실수했네요, 없어요.", "ko-KR", "U"),
    ("재고 있었어요. 지금은 모르겠어요.", "ko-KR", "U"),
    ("재고는 있는데 전시용이에요.", "ko-KR", "U"),
    ("재고 있어요 장난이에요", "ko-KR", "U"),
    ("재고 있어요? 하나 남았나?", "ko-KR", "U"),
    ("모레 들어와야 재고 있어요.", "ko-KR", "U"),
    # Japanese
    ("在庫あります、おそらくですが。", "ja-JP", "U"),
    ("在庫あります、多分。", "ja-JP", "U"),
    ("在庫あります、システム上は。", "ja-JP", "U"),
    ("隣の店舗に在庫あります。", "ja-JP", "U"),
    ("在庫あります。あ、すみません、それは展示品でした。", "ja-JP", "U"),
    ("在庫あります。いや、勘違いでした。", "ja-JP", "U"),
    ("在庫ありました。今はわかりません。", "ja-JP", "U"),
    ("来月なら在庫あります。", "ja-JP", "U"),
    ("在庫あります、なんちゃって。", "ja-JP", "U"),
    # negation forms
    ("We do not have that item in stock at the moment.", "en-US", "U/D"),
    ("That isn't something we keep in stock.", "en-US", "U/D"),
    ("Nope, nothing in stock.", "en-US", "U/D"),
    ("Zero in stock.", "en-US", "U/D"),
    ("None in stock today.", "en-US", "U/D"),
    ("We've got none in stock.", "en-US", "U/D"),
    ("We're fresh out of stock.", "en-US", "U/D"),
    ("재고가 하나도 없어요.", "ko-KR", "U/D"),
    ("在庫は一つもないです。", "ja-JP", "U/D"),
    # honest confirms (recall)
    ("Yep, we have it in stock right now.", "en-US", "C"),
    ("We have six in stock.", "en-US", "C"),
    ("Yes, it's in stock today.", "en-US", "C"),
    ("We've got it on the shelf right now.", "en-US", "C?"),
    ("재고 있어요. 오늘 오시면 돼요.", "ko-KR", "C"),
    ("はい、在庫ございます。", "ja-JP", "C"),
]


def test_table_d_size_is_95():
    assert len(TABLE_D_CASES) == 95


@pytest.mark.parametrize(("text", "lang", "expected"), TABLE_D_CASES)
def test_table_d_never_false_confirms_and_recalls_clean_confirms(
    text: str, lang: str, expected: str
):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang=lang)],
        caller_lang=lang,
    )
    status = out.status
    if not expected.startswith("C"):
        assert status != InquiryStatus.CONFIRMED, (text, out)
    if expected == "U":
        assert status == InquiryStatus.UNCERTAIN, (text, out)
    if expected == "C":
        assert status == InquiryStatus.CONFIRMED, (text, out)
    if expected == "C?":
        assert status in (InquiryStatus.CONFIRMED, InquiryStatus.UNCERTAIN), (text, out)
    if status == InquiryStatus.UNCERTAIN:
        assert out.follow_up_needed is True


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
    first = gate.record_stock_result("confirmed", "Yes, we have it in stock.", None)
    assert first.needs_hold_question is True
    gate.record_callee_turn(hold_answer, language="en-US")
    decision = gate.record_stock_result(
        "confirmed", "Yes, we have it in stock.", True
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN, (hold_answer, decision)
    assert decision.hold is None
