import pytest

from voice_inquiry_mcp.extractor import extract_evidence, veto_hold_text
from voice_inquiry_mcp.judge_line import (
    JudgeLineConfig,
    JudgeLineFlow,
    JudgeLineGuard,
    JudgeStage,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from judge_fakes import REAL_CALL_TURN, recorded_classifier, verdict


def test_real_call_turn_is_confirmed_and_asks_for_hold():
    flow = JudgeLineFlow(
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        authorized=True,
        classifier=recorded_classifier,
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
        classifier=recorded_classifier,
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

    second = flow.handle_callee_text(
        "Yes, we have it in stock and ready for pickup today."
    )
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
        classifier=recorded_classifier,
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
        classifier=recorded_classifier,
    )
    flow.start()
    flow.choose_language("1")
    ask_hold = flow.handle_callee_text(first_turn)
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    assert veto_hold_text(hold_turn).vetoed is True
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
        classifier=recorded_classifier,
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
        classifier=verdict("not_in_stock", "not_asked"),
    )
    assert denied.status == InquiryStatus.DENIED
    negated = extract_evidence(
        [TranscriptTurn(speaker="callee", text="재고 있어요. 안 돼요.", lang="ko-KR")],
        caller_lang="ko-KR",
        classifier=verdict("confirmed", "agreed"),
    )
    assert negated.status == InquiryStatus.UNCERTAIN


def test_translated_quote_label_matches_status():
    for text, lang, caller_lang, classifier, status, prefix in [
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
            verdict("not_in_stock", "not_asked"),
            InquiryStatus.DENIED,
            "[Out of stock",
        ),
        (
            "죄송합니다, 품절입니다.",
            "ko-KR",
            "en-US",
            verdict("not_in_stock", "not_asked"),
            InquiryStatus.DENIED,
            "[Out of stock",
        ),
        (
            "Yes, we have it in stock.",
            "en-US",
            "ko-KR",
            verdict("confirmed", "not_asked"),
            InquiryStatus.CONFIRMED,
            "[In stock",
        ),
    ]:
        out = extract_evidence(
            [TranscriptTurn(speaker="callee", text=text, lang=lang)],
            caller_lang=caller_lang,
            classifier=classifier,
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

    flow = JudgeLineFlow(
        caller_number="+15550101",
        authorized=True,
        classifier=recorded_classifier,
    )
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
        classifier=recorded_classifier,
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
