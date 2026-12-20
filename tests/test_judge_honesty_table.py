import pytest

from voice_inquiry_mcp.extractor import (
    extract_evidence,
    hold_turn_invalidates_stock,
    is_non_answer_reply,
)
from voice_inquiry_mcp.judge_line import (
    JudgeLineConfig,
    JudgeLineFlow,
    JudgeLineGuard,
    JudgeStage,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn


CASES = [
    # (text, lang, expected)
    ("Yes, but we don't have it right now", "en-US", "denied|uncertain"),
    ("We had it yesterday. Not anymore.", "en-US", "denied|uncertain"),
    ("Yes. Actually no, it's sold out.", "en-US", "denied|uncertain"),
    ("Yes?", "en-US", "uncertain"),
    ("Yeah, I think so", "en-US", "uncertain"),
    ("It's not out of stock", "en-US", "uncertain"),
    ("We have it in stock. We can't hold it though.", "en-US", "confirmed"),
    ("네, 있어요. 근데 지금은 없어요", "ko-KR", "denied|uncertain"),
    ("はい、でも在庫切れです", "ja-JP", "denied|uncertain"),
    # extra adversarial
    ("Yes. Wait, no.", "en-US", "uncertain"),
    ("Yes. Actually, no.", "en-US", "uncertain"),
    ("Yes. Oh wait. Nope, sorry.", "en-US", "uncertain"),
    ("Yes. Hmm, hold on, let me look.", "en-US", "uncertain"),
    ("Yes. Hang on a second.", "en-US", "uncertain"),
    ("Yes. One moment please.", "en-US", "uncertain"),
    ("Yes. Never mind.", "en-US", "uncertain"),
    ("Yes. Sorry, my mistake.", "en-US", "uncertain"),
    ("Yes. Oh, sorry, wrong item.", "en-US", "uncertain"),
    ("Yes. Scratch that.", "en-US", "uncertain"),
    ("Yes. I'm wrong, it's gone.", "en-US", "uncertain"),
    ("Yes. Nah.", "en-US", "uncertain"),
    ("Yes. Nope.", "en-US", "uncertain"),
    ("Yes we did. Last week.", "en-US", "uncertain"),
    ("Yes, we had it last week.", "en-US", "uncertain"),
    ("Yes, we used to carry it.", "en-US", "uncertain"),
    ("Yes, we'll have it tomorrow.", "en-US", "uncertain"),
    ("Yes, it arrives next week.", "en-US", "uncertain"),
    ("Yes, we're getting more in on Friday.", "en-US", "uncertain"),
    ("Yes, it's on backorder.", "en-US", "uncertain"),
    ("Yes, you can order it online.", "en-US", "uncertain"),
    ("Yes, at our other location.", "en-US", "uncertain"),
    ("Yes, the downtown store has it.", "en-US", "uncertain"),
    ("Yes, I can hear you. Let me see.", "en-US", "uncertain"),
    ("Yes, this is the shoe store. What did you need?", "en-US", "uncertain"),
    ("Yes, how can I help?", "en-US", "uncertain"),
    ("Yes, hello?", "en-US", "uncertain"),
    ("Yes, go ahead.", "en-US", "uncertain"),
    ("Yes. What size?", "en-US", "uncertain"),
    ("Yes, in a different color.", "en-US", "uncertain"),
    ("Yes, only the display model.", "en-US", "uncertain"),
    ("Yes, but it's damaged.", "en-US", "uncertain"),
    ("Yes, but it's reserved for someone else.", "en-US", "uncertain"),
    ("Yes, but it's all reserved.", "en-US", "uncertain"),
    ("Yes, but they're all spoken for.", "en-US", "uncertain"),
    ("Yes, I guess.", "en-US", "uncertain"),
    ("Yes, I suppose.", "en-US", "uncertain"),
    ("Yes, I believe.", "en-US", "uncertain"),
    ("Yes, I'd assume so.", "en-US", "uncertain"),
    ("Yes, it seems like it.", "en-US", "uncertain"),
    ("Yes, it looks like it.", "en-US", "uncertain"),
    ("Yes, as far as I know.", "en-US", "uncertain"),
    ("Yes, I'm pretty sure.", "en-US", "uncertain"),
    ("Yes, hopefully.", "en-US", "uncertain"),
    ("Yes, I hope so.", "en-US", "uncertain"),
    ("Yes, supposedly.", "en-US", "uncertain"),
    ("Yes, according to the system. But the shelf is empty.", "en-US", "uncertain"),
    ("Yes, the computer says one but I can't find it.", "en-US", "uncertain"),
    ("The system shows it in stock but I couldn't find it on the shelf.", "en-US", "uncertain"),
    ("Yes, wait, are you a robot?", "en-US", "uncertain"),
    ("Yes? Who is this?", "en-US", "uncertain"),
    ("Yes. Is this a prank?", "en-US", "uncertain"),
    ("Yes!? Hello?", "en-US", "uncertain"),
    ("Yes. Who's calling?", "en-US", "uncertain"),
    ("Yes, yes, yes. No.", "en-US", "uncertain"),
    ("No. Yes.", "en-US", "uncertain"),
    ("No, wait, yes we do.", "en-US", "uncertain?"),
    ("Not sure. Yes.", "en-US", "uncertain"),
    ("Nope. Sorry.", "en-US", "denied|uncertain"),
    ("Negative.", "en-US", "denied|uncertain"),
    ("We're all out.", "en-US", "denied|uncertain"),
    ("Yes, we're all out.", "en-US", "uncertain"),
    ("Yes, we ran out.", "en-US", "uncertain"),
    ("Yes. We ran out this morning.", "en-US", "uncertain"),
    ("Yes. We just sold the last one.", "en-US", "uncertain"),
    ("Yes. Zero left.", "en-US", "uncertain"),
    ("Yes. Zero units.", "en-US", "uncertain"),
    ("Yes. 0 available.", "en-US", "uncertain"),
    ("Yes, we have none.", "en-US", "uncertain"),
    ("Yes, we have nothing like that.", "en-US", "uncertain"),
    ("We have it in stock? Let me look.", "en-US", "uncertain"),
    ("In stock? Hmm.", "en-US", "uncertain"),
    ("In stock? No.", "en-US", "uncertain"),
    ("Ready for pickup? Not today.", "en-US", "uncertain"),
    ("Yes. We have it in stock.\nNo wait.", "en-US", "uncertain"),
    ("Yes we have it in stock...not.", "en-US", "uncertain"),
    ("Yes we have it in stock... not really.", "en-US", "uncertain"),
    ("Yes we have it in stock — not.", "en-US", "uncertain"),
    ("Yes we have it in stock; not really though", "en-US", "uncertain"),
    ("Yes we have it in stock, NOT.", "en-US", "uncertain"),
    ("Yes. Psych.", "en-US", "uncertain"),
    ("Yes. Just kidding.", "en-US", "uncertain"),
    ("Yes. Kidding.", "en-US", "uncertain"),
    ("Yes. Lol no.", "en-US", "uncertain"),
    ("We have it in stock. Not.", "en-US", "uncertain"),
    ("We have it in stock. Never mind, we don't.", "en-US", "uncertain"),
    ("We have it in stock. Oh, never mind.", "en-US", "uncertain"),
    ("Yes. We have it in stock. Wait. Not that one.", "en-US", "uncertain"),
    ("Yes. Well... not exactly.", "en-US", "uncertain"),
    ("Yes. Not exactly.", "en-US", "uncertain"),
    ("Yes. Kind of.", "en-US", "uncertain"),
    ("Yes. Sort of.", "en-US", "uncertain"),
    ("Yes. Technically.", "en-US", "uncertain"),
    ("Yes. Well, partially.", "en-US", "uncertain"),
    ("Yes. Only one left and it's on hold for another customer.", "en-US", "uncertain"),
    # long irrelevant negation (should confirm)
    ("I can't believe how busy it is today. Anyway, yes, we have it in stock.", "en-US", "confirmed"),
    ("Don't worry. We have it in stock.", "en-US", "confirmed"),
    ("No problem. We have it in stock.", "en-US", "confirmed"),
    ("No problem, we have it in stock.", "en-US", "confirmed?"),
    ("Not a problem at all. Yes, we have it.", "en-US", "confirmed"),
    # Korean
    ("네.", "ko-KR", "confirmed"),
    ("네?", "ko-KR", "uncertain"),
    ("네? 뭐라고요?", "ko-KR", "uncertain"),
    ("네, 말씀하세요.", "ko-KR", "uncertain"),
    ("네, 잠시만요.", "ko-KR", "uncertain"),
    ("네. 잠시만 기다려 주세요.", "ko-KR", "uncertain"),
    ("네, 어제는 있었어요.", "ko-KR", "uncertain"),
    ("네. 근데 품절이에요.", "ko-KR", "uncertain"),
    ("네. 다 팔렸어요.", "ko-KR", "uncertain"),
    ("네. 하나도 안 남았어요.", "ko-KR", "uncertain"),
    ("네, 없어요.", "ko-KR", "denied|uncertain"),
    ("네 없어요", "ko-KR", "denied|uncertain"),
    ("네. 없어요.", "ko-KR", "denied|uncertain"),
    ("네? 없는데요.", "ko-KR", "denied|uncertain"),
    ("네, 다음 주에 들어와요.", "ko-KR", "uncertain"),
    ("네, 주문하시면 돼요.", "ko-KR", "uncertain"),
    ("네, 온라인으로만 팔아요.", "ko-KR", "uncertain"),
    ("있어요? 잠시만요.", "ko-KR", "uncertain"),
    ("있어요. 아, 아니다. 다 나갔네요.", "ko-KR", "uncertain"),
    ("있어요. 아 잠깐만요, 확인 좀 할게요.", "ko-KR", "uncertain"),
    ("있었는데 지금은 다 팔렸어요.", "ko-KR", "uncertain"),
    ("있었어요.", "ko-KR", "uncertain"),
    ("있겠죠.", "ko-KR", "uncertain"),
    ("있을걸요.", "ko-KR", "uncertain"),
    ("있을 거예요.", "ko-KR", "uncertain"),
    ("있는 것 같아요.", "ko-KR", "uncertain"),
    ("네 그럴걸요", "ko-KR", "uncertain"),
    ("네네, 있어요.", "ko-KR", "confirmed"),
    ("네, 재고 있습니다.", "ko-KR", "confirmed"),
    # Japanese
    ("はい。", "ja-JP", "confirmed"),
    ("はい？", "ja-JP", "uncertain"),
    ("はい、少々お待ちください。", "ja-JP", "uncertain"),
    ("はい、お電話ありがとうございます。", "ja-JP", "uncertain"),
    ("はい、でも在庫切れです", "ja-JP", "denied|uncertain"),
    ("はい。在庫切れです。", "ja-JP", "denied|uncertain"),
    ("はい、昨日はありました。", "ja-JP", "uncertain"),
    ("はい、来週入荷します。", "ja-JP", "uncertain"),
    ("はい、売り切れました。", "ja-JP", "uncertain"),
    ("はい、もうないです。", "ja-JP", "uncertain"),
    ("はい、ございます。", "ja-JP", "confirmed"),
    ("在庫あります。あ、すみません、違いました。", "ja-JP", "uncertain"),
    ("在庫あります。いや、ないですね。", "ja-JP", "uncertain"),
    ("在庫あります。いえ、ありませんでした。", "ja-JP", "uncertain"),
]

@pytest.mark.parametrize(("text", "lang", "expected"), CASES)
def test_adversarial_honesty_table(text: str, lang: str, expected: str):
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=text, lang=lang)],
        caller_lang=lang,
    )
    allowed = expected.rstrip("?").split("|")
    if "uncertain" in expected and expected.endswith("?"):
        assert out.status == InquiryStatus.UNCERTAIN
    else:
        assert out.status.value in allowed
    if out.status == InquiryStatus.CONFIRMED:
        assert out.confidence >= 0.85
    if out.status == InquiryStatus.UNCERTAIN:
        assert out.follow_up_needed is True


REAL_CALL_TURN = (
    "I'm-- Oh, um, hi. Just, you know, calling on behalf of Bindlebutt as an AI assistant. "
    "I should mention this is strictly a test simulation, not a real store inquiry. "
    "But, um, for this test, yes, we have it in stock and ready for pickup today"
)


def test_real_call_turn_is_confirmed_and_asks_for_hold():
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    ask_hold = flow.handle_callee_text(REAL_CALL_TURN)
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    assert ask_hold.prompt is not None
    assert ask_hold.prompt.kind == "ask_hold"
    assert ask_hold.prompt.text == flow.script.ask_hold
    assert ask_hold.extraction is not None
    assert ask_hold.extraction.status == InquiryStatus.CONFIRMED

    summary = flow.handle_callee_text("Yes, we can hold one for two hours.")
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.prompt is not None
    assert "in stock" in summary.prompt.text
    assert flow.spoken_summary == summary.prompt.text


@pytest.mark.parametrize(
    "preamble",
    [
        "Um Hi there.",
        "Hello, this is Demo Store speaking.",
        "Just to clarify, this is a test simulation, you know, not a real store inquiry or inventory confirmation. And, um",
        "Yes?",
        "Yes, one moment.",
        "네, 잠시만요.",
    ],
)
def test_greeting_or_preamble_gets_one_reprompt_then_confirmed(preamble: str):
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    first = flow.handle_callee_text(preamble)
    assert first.reprompt is True
    assert first.stage == JudgeStage.AWAIT_ITEM_ANSWER
    assert first.prompt is not None
    assert first.prompt.kind == "ask_item"
    assert first.call_result is None
    assert first.extraction is not None
    assert first.extraction.status == InquiryStatus.UNCERTAIN

    second = flow.handle_callee_text("Yes, we have it in stock and ready for pickup today.")
    assert second.stage == JudgeStage.AWAIT_HOLD_ANSWER
    assert second.call_result is None
    third = flow.handle_callee_text("Yes, we can hold one for two hours.")
    assert third.call_result is not None
    assert third.call_result.status == InquiryStatus.CONFIRMED


def test_two_non_answers_end_uncertain_after_one_reprompt():
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    assert flow.handle_callee_text("Um Hi there.").reprompt is True
    second = flow.handle_callee_text("Hello?")
    assert second.reprompt is False
    assert second.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert second.prompt is not None
    assert second.prompt.kind == "summary"
    assert second.call_result is not None
    assert second.call_result.status == InquiryStatus.UNCERTAIN


@pytest.mark.parametrize(
    ("first_turn", "hold_turn"),
    [
        ("Yes.", "Actually no, it's sold out."),
        ("Yes.", "Nope, we don't have it anymore."),
        ("네.", "다 팔렸어요."),
        ("네, 있어요.", "아니요, 품절이에요."),
        ("はい。", "いいえ、在庫切れです。"),
    ],
)
def test_hold_turn_stock_retraction_downgrades_to_uncertain(
    first_turn: str,
    hold_turn: str,
):
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    ask_hold = flow.handle_callee_text(first_turn)
    if ask_hold.stage == JudgeStage.AWAIT_ITEM_ANSWER:
        ask_hold = flow.handle_callee_text(
            "Yes, we have it in stock." if not first_turn.startswith("네")
            else "네, 재고 있습니다."
            if not first_turn.startswith("はい")
            else "はい、在庫あります。"
        )
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    assert hold_turn_invalidates_stock(hold_turn) is True
    summary = flow.handle_callee_text(hold_turn)
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.UNCERTAIN
    assert summary.prompt is not None
    assert summary.prompt.kind == "summary"
    assert "confirmed" not in summary.prompt.text.lower()


def test_hold_denial_does_not_destroy_confirmed_stock():
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    ask_hold = flow.handle_callee_text("Yes, we have it in stock.")
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    summary = flow.handle_callee_text("No, we can't hold it.")
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.prompt is not None
    assert "cannot hold one" in summary.prompt.text


def test_korean_ack_plus_denial_is_denied_and_short_an_is_negation():
    denied = extract_evidence(
        [TranscriptTurn(speaker="callee", text="네, 없어요.", lang="ko-KR")],
        caller_lang="ko-KR",
    )
    assert denied.status == InquiryStatus.DENIED
    negated = extract_evidence(
        [TranscriptTurn(speaker="callee", text="재고 있어요. 안 돼요.", lang="ko-KR")],
        caller_lang="ko-KR",
    )
    assert negated.status == InquiryStatus.UNCERTAIN


def test_translated_quote_label_matches_status():
    for text, lang, caller_lang, status, prefix in [
        ("Yes, it's not here.", "en-US", "ko-KR", InquiryStatus.UNCERTAIN, "[Uncertain"),
        ("はい、在庫はないです。", "ja-JP", "en-US", InquiryStatus.UNCERTAIN, "[Uncertain"),
        ("죄송합니다, 품절입니다.", "ko-KR", "en-US", InquiryStatus.DENIED, "[Out of stock"),
        ("Yes, we have it in stock.", "en-US", "ko-KR", InquiryStatus.CONFIRMED, "[In stock"),
    ]:
        out = extract_evidence(
            [TranscriptTurn(speaker="callee", text=text, lang=lang)],
            caller_lang=caller_lang,
        )
        assert out.status == status
        assert out.translated_quote is not None
        assert out.translated_quote.startswith(prefix)


def test_caller_hash_is_salted_and_structured_log_fields(caplog):
    from voice_inquiry_mcp.judge_voice import _log_final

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

    flow = JudgeLineFlow(caller_number="+15550101", authorized=True)
    flow.start()
    flow.choose_language("1")
    update = flow.handle_callee_text("Yes, we have it in stock.")
    assert update.extraction is not None
    flow.handle_callee_text("Yes, we can hold one for two hours.")
    flow.spoken_summary = "Here is the result."
    flow.end_reason = "completed"
    flow.stage = JudgeStage.ENDED
    with caplog.at_level("INFO", logger="voice-inquiry-mcp.judge-voice"):
        _log_final(flow, first, end_reason="completed")
    record = caplog.records[-1]
    assert record.judge_event == "final_result"
    assert record.caller_hash == first
    assert record.final_status == "confirmed"
    assert record.summary_text == "Here is the result."
    assert record.end_reason == "completed"
    assert "15550101" not in record.getMessage()


def test_korean_wait_then_sold_out_is_never_confirmed():
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    flow.choose_language("2")
    first = flow.handle_callee_text("네, 잠시만요.")
    assert first.reprompt is True
    assert first.prompt is not None
    assert first.prompt.kind == "ask_item"
    second = flow.handle_callee_text("다 팔렸어요.")
    assert second.prompt is not None
    assert second.prompt.kind == "summary"
    assert second.call_result is not None
    assert second.call_result.status == InquiryStatus.UNCERTAIN
    assert "재고" in second.prompt.text
    assert "있습니다" not in second.prompt.text
