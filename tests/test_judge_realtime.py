import json

import pytest

from voice_inquiry_mcp.classifier import ClassifierStock
from voice_inquiry_mcp.extractor import extract_evidence
from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.judge_realtime import (
    FINISH_CALL_TOOL,
    MAX_STOCK_REASKS,
    REALTIME_MODEL,
    REALTIME_TRANSCRIPTION_MODEL,
    RECORD_STOCK_RESULT_TOOL,
    RealtimeJudgeGate,
    RealtimeVoiceSettings,
    fixed_opening_text,
    normalize_tool_hold,
    normalize_tool_status,
    realtime_instructions,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from judge_fakes import REAL_CALL_TURN, recorded_classifier, verdict


def test_realtime_settings_match_the_live_call_agent_stack():
    settings = RealtimeVoiceSettings()
    assert settings.model == REALTIME_MODEL == "openai/gpt-realtime-2.1"
    assert settings.voice == "marin"
    assert settings.speed == 1.08
    assert settings.vad_threshold == 0.55
    assert settings.prefix_padding_ms == 260
    assert settings.silence_duration_ms == 250
    assert settings.transcription_model == REALTIME_TRANSCRIPTION_MODEL == (
        "gpt-4o-mini-transcribe"
    )
    assert settings.transcription_language is None
    assert settings.reasoning_effort == "minimal"
    assert settings.noise_reduction == "near_field"
    assert settings.barge_in is True
    assert settings.prewarm is True
    assert RealtimeVoiceSettings(speed=99).speed == 1.5
    assert RealtimeVoiceSettings(vad_threshold=0).vad_threshold == 0.1
    assert RealtimeVoiceSettings(prefix_padding_ms=-1).prefix_padding_ms == 0
    assert RealtimeVoiceSettings(silence_duration_ms=1).silence_duration_ms == 150


def test_fixed_opening_and_instructions_keep_the_disclosure_and_goal():
    cfg = JudgeLineConfig(item="Trail Shoes", store_name="Demo Store", hold_hours=2)
    opening = fixed_opening_text(cfg)
    assert opening == (
        "Hello, this is an AI assistant calling Demo Store. "
        "Do you have Trail Shoes in stock, and can you hold one for two hours?"
    )
    instructions = realtime_instructions(cfg)
    assert "AI-assistant disclosure" in instructions
    assert "record_stock_result" in instructions
    assert "hold=null" in instructions
    assert "Never call any phone number" in instructions
    assert "never end the call for that" in instructions
    assert "app speaks the gated one-sentence summary" in instructions
    assert "Never speak a stock or hold result yourself" in instructions
    assert "app itself speaks every fixed line" in instructions


def test_tool_schema_contract():
    assert RECORD_STOCK_RESULT_TOOL["name"] == "record_stock_result"
    params = RECORD_STOCK_RESULT_TOOL["parameters"]
    assert params["required"] == ["status", "evidence_quote", "hold"]
    assert params["properties"]["status"]["enum"] == [
        "confirmed",
        "denied",
        "uncertain",
    ]
    assert params["properties"]["hold"]["type"] == ["boolean", "null"]
    assert FINISH_CALL_TOOL["name"] == "finish_call"


@pytest.mark.parametrize(
    ("raw", "expected", "valid"),
    [
        ("confirmed", InquiryStatus.CONFIRMED, True),
        ("Denied", InquiryStatus.DENIED, True),
        ("UNCERTAIN", InquiryStatus.UNCERTAIN, True),
        ("maybe", InquiryStatus.UNCERTAIN, False),
        ("", InquiryStatus.UNCERTAIN, False),
        (None, InquiryStatus.UNCERTAIN, False),
    ],
)
def test_tool_status_normalization(raw, expected, valid):
    assert normalize_tool_status(raw) == (expected, valid)


@pytest.mark.parametrize(
    ("raw", "expected", "valid"),
    [
        (True, True, True),
        (False, False, True),
        (None, None, True),
        ("true", True, True),
        ("yes", True, True),
        ("false", False, True),
        ("no", False, True),
        ("unknown", None, True),
        ("not discussed", None, True),
        ("bogus", None, False),
    ],
)
def test_tool_hold_normalization(raw, expected, valid):
    assert normalize_tool_hold(raw) == (expected, valid)


def test_real_call_turn_is_confirmed_and_hold_is_resolved_by_classifier():
    gate = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        caller_lang="en-US",
    )
    gate.record_callee_turn(REAL_CALL_TURN, language="en-US")
    pending = gate.record_stock_result(
        "confirmed",
        REAL_CALL_TURN,
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote=REAL_CALL_TURN),
    )
    assert pending.final_status == InquiryStatus.CONFIRMED
    assert pending.classifier_status == ClassifierStock.CONFIRMED
    assert pending.agreement is True
    assert pending.needs_hold_question is True
    assert pending.summary_text is None
    assert pending.tool_response()["next_action"] == "ask_hold_question"
    assert gate.final_decision is None

    hold_turn = "Yes, we can hold one for two hours."
    gate.record_callee_turn(hold_turn, language="en-US")
    done = gate.record_stock_result(
        "confirmed",
        REAL_CALL_TURN,
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote=REAL_CALL_TURN),
    )
    assert done.final_status == InquiryStatus.CONFIRMED
    assert done.hold is True
    assert done.hold_resolved is True
    assert done.needs_hold_question is False
    assert done.summary_text is not None
    assert "Trail Shoes in stock" in done.summary_text
    assert "can hold one for two hours" in done.summary_text
    assert done.summary_lang == "en-US"
    response = done.tool_response()
    assert response["classifier_status"] == "confirmed"
    assert response["classifier_hold"] == "agreed"
    assert response["veto_reason"] is None
    assert response["evidence_ok"] is True
    assert response["spoken_summary"] == done.summary_text
    assert response["summary_source"] == "gated_result"
    assert response["next_action"] == "say_goodbye_and_finish_call"


def test_hold_declined_keeps_confirmed_stock_without_hold_claim():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    gate.record_callee_turn("No, we can't hold it.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        False,
        classifier=verdict("confirmed", "declined", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.hold is False
    assert decision.summary_text is not None
    assert "cannot hold" in decision.summary_text
    assert decision.tool_response()["spoken_summary"] == decision.summary_text


def test_unclear_hold_keeps_confirmed_stock_with_hold_unknown_summary():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn("Yes, we have it in stock.")
    assert (
        gate.record_stock_result(
            "confirmed",
            "Yes, we have it in stock.",
            None,
            classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
        ).needs_hold_question
        is True
    )
    gate.record_callee_turn("Hmm.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "unclear", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.hold is None
    assert decision.hold_unparsed is True
    assert decision.gate_reason == "hold_unparsed"
    assert decision.summary_text == (
        "Here is the result: Demo Store has Trail Shoes in stock."
    )
    assert decision.tool_response()["spoken_summary"] == decision.summary_text


def test_conditional_hold_downgrades_to_uncertain():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn("Yes, we have it in stock.")
    gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    gate.record_callee_turn("It depends on the situation.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "conditional", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.gate_reason == "hold_conditional"
    assert decision.hold is None


def test_late_stock_retraction_on_hold_turn_becomes_uncertain():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    gate.record_callee_turn("Actually no, it's sold out.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "unclear", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.gate_reason == "retraction"
    assert decision.hold is None
    assert decision.summary_text is not None
    assert "uncertain" in decision.summary_text.lower()
    assert decision.tool_response()["final_status"] == "uncertain"


def test_stock_retraction_and_veto_only_downgrade_confirms():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes.")
    gate.record_callee_turn("Actually no, it's sold out.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes."),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.gate_reason.startswith("veto_")
    assert decision.vetoed is True
    assert decision.veto_reason in (
        "negation",
        "zero_quantity",
        "hedge",
        "third_party",
        "question",
    )


@pytest.mark.parametrize(
    ("transcript", "classifier", "tool_status", "tool_quote", "hold", "expected_reason"),
    [
        (
            ["Yes, we have it in stock."],
            verdict("confirmed", "not_asked"),
            "denied",
            "Yes, we have it in stock.",
            None,
            "disagreement",
        ),
        (
            ["Yes, we have it in stock."],
            verdict("confirmed", "not_asked"),
            "uncertain",
            "Yes, we have it in stock.",
            None,
            "disagreement",
        ),
        (
            ["Sorry, that item is sold out."],
            verdict("not_in_stock", "not_asked"),
            "confirmed",
            "Sorry, that item is sold out.",
            None,
            "disagreement",
        ),
        (
            ["I think we have it in stock."],
            verdict("uncertain", "not_asked"),
            "confirmed",
            "I think we have it in stock.",
            None,
            "disagreement",
        ),
        (
            ["Yes, we have it in stock."],
            verdict("confirmed", "not_asked"),
            "confirmed",
            "we don't have it",
            False,
            "evidence_mismatch",
        ),
        (
            ["Yes, we have it in stock."],
            verdict("confirmed", "not_asked"),
            "confirmed",
            "",
            False,
            "missing_evidence",
        ),
        (
            ["Yes, we have it in stock."],
            verdict("confirmed", "not_asked"),
            "maybe",
            "Yes, we have it in stock.",
            False,
            "invalid_tool_status",
        ),
        (
            ["Yes, we have it in stock."],
            verdict("confirmed", "not_asked"),
            "confirmed",
            "Yes, we have it in stock.",
            "bogus",
            "invalid_hold",
        ),
        (
            ["Yes, we have it in stock."],
            verdict("uncertain", "not_asked", error="timeout"),
            "confirmed",
            "Yes, we have it in stock.",
            None,
            "classifier_error",
        ),
    ],
)
def test_tool_disagreement_invalid_result_or_classifier_error_is_uncertain(
    transcript,
    classifier,
    tool_status,
    tool_quote,
    hold,
    expected_reason,
):
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    for turn in transcript:
        gate.record_callee_turn(turn)
    decision = gate.record_stock_result(
        tool_status, tool_quote, hold, classifier=classifier
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.gate_reason == expected_reason
    assert decision.summary_text is not None
    assert decision.follow_up_needed is True
    assert decision.tool_response()["final_status"] == "uncertain"


def test_both_opinions_denied_returns_denied():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Sorry, that item is sold out.")
    decision = gate.record_stock_result(
        "denied",
        "Sorry, that item is sold out.",
        None,
        classifier=verdict(
            "not_in_stock",
            "not_asked",
            evidence_quote="Sorry, that item is sold out.",
        ),
    )
    assert decision.final_status == InquiryStatus.DENIED
    assert decision.agreement is True
    assert "does not have" in (decision.summary_text or "")


def test_veto_classifier_confirms_with_tool_confirmed_but_rules_block():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("I can't guarantee it, but we have it in stock.")
    decision = gate.record_stock_result(
        "confirmed",
        "I can't guarantee it, but we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="I can't guarantee it, but we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.vetoed is True
    assert decision.veto_reason == "negation"
    assert decision.gate_reason == "veto_negation"


def test_classifier_error_never_confirms():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("uncertain", "unclear", error="invalid_json"),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.classifier_error == "invalid_json"
    assert decision.gate_reason == "classifier_error"


def test_missing_classifier_fails_closed():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    decision = gate.record_stock_result("confirmed", "Yes, we have it in stock.", None)
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.classifier_error == "missing_classifier"


def test_korean_and_japanese_summaries_use_the_caller_language():
    ko = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes", store_name="Demo Store"),
        caller_lang="ko-KR",
    )
    ko.record_callee_turn("네, 재고 있습니다.", language="ko-KR")
    ko.record_callee_turn("네, 두 시간 동안 보류할 수 있습니다.", language="ko-KR")
    ko_decision = ko.record_stock_result(
        "confirmed",
        "네, 재고 있습니다.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="네, 재고 있습니다."),
    )
    assert ko_decision.final_status == InquiryStatus.CONFIRMED
    assert ko_decision.summary_lang == "ko-KR"
    assert ko_decision.summary_text is not None
    assert "보류할 수 있습니다" in ko_decision.summary_text

    ja = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes", store_name="Demo Store"),
        caller_lang="ja-JP",
    )
    ja.record_callee_turn("はい、在庫あります。", language="ja-JP")
    ja_decision = ja.record_stock_result(
        "confirmed",
        "はい、在庫あります。",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="はい、在庫あります。"),
    )
    assert ja_decision.final_status == InquiryStatus.CONFIRMED
    assert ja_decision.needs_hold_question is True
    assert ja_decision.summary_lang == "ja-JP"


def test_korean_wait_and_question_disagree_with_tool_confirmation():
    for turns in [
        ["네, 잠시만요."],
        ["네?"],
        ["네, 말씀하세요."],
        ["네, 다음 주에 들어와요."],
    ]:
        gate = RealtimeJudgeGate(
            JudgeLineConfig(live_mode=True),
            caller_lang="ko-KR",
        )
        for turn in turns:
            gate.record_callee_turn(turn, language="ko-KR")
        decision = gate.record_stock_result(
            "confirmed",
            turns[-1],
            False,
            classifier=verdict("uncertain", "unclear"),
        )
        assert decision.final_status == InquiryStatus.UNCERTAIN


class MockRealtimeModel:
    """A tiny mocked realtime model: it can only repeat the tool's gated summary."""

    def __init__(self, gate: RealtimeJudgeGate) -> None:
        self.gate = gate
        self.tool_calls: list[dict[str, object]] = []
        self.spoken_texts: list[str] = []
        self.finished = False

    def call_tool(self, name: str, **arguments: object) -> dict[str, object]:
        self.tool_calls.append({"name": name, "arguments": arguments})
        if name == "record_stock_result":
            status = arguments.get("status")
            quote = arguments.get("evidence_quote", "")
            hold = arguments.get("hold")
            decision = self.gate.record_stock_result(
                status,
                quote,
                hold,
                classifier=recorded_classifier(self.gate.transcript),
            )
            response = decision.tool_response()
            if response.get("spoken_summary"):
                self.spoken_texts.append(str(response["spoken_summary"]))
            return response
        if name == "finish_call":
            self.finished = True
            self.gate.mark_finished(str(arguments.get("reason") or "completed"))
            return {"ok": True}
        return {"ok": False, "error": f"unknown tool {name}"}


def test_mock_model_tool_contract_speaks_only_the_gated_summary():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(REAL_CALL_TURN)
    model = MockRealtimeModel(gate)
    first = model.call_tool(
        "record_stock_result",
        status="confirmed",
        evidence_quote=REAL_CALL_TURN,
        hold=None,
    )
    assert first["needs_hold_question"] is True
    assert first["spoken_summary"] is None
    assert model.spoken_texts == []

    gate.record_callee_turn("Yes, we can hold one for two hours.")
    final = model.call_tool(
        "record_stock_result",
        status="confirmed",
        evidence_quote=REAL_CALL_TURN,
        hold=True,
    )
    assert final["final_status"] == "confirmed"
    assert final["spoken_summary"] == gate.final_decision.summary_text
    assert final["summary_source"] == "gated_result"
    assert model.spoken_texts == [gate.final_decision.summary_text]
    assert model.call_tool("finish_call", reason="completed") == {"ok": True}
    assert model.finished is True
    assert gate.finished is True
    payload = gate.final_payload()
    assert payload["final_status"] == "confirmed"
    assert payload["summary_text"] == final["spoken_summary"]
    assert payload["summary_spoken"] is gate.summary_spoken is False
    gate.mark_summary_spoken()
    assert gate.final_payload()["summary_spoken"] is True
    assert payload["end_reason"] == "completed" or gate.end_reason == "completed"


def test_mock_model_cannot_free_speak_a_confirmed_summary_on_a_retraction():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes.")
    gate.record_callee_turn("Actually no, it's sold out.")
    model = MockRealtimeModel(gate)
    response = model.call_tool(
        "record_stock_result",
        status="confirmed",
        evidence_quote="Yes.",
        hold=True,
    )
    assert response["final_status"] == "uncertain"
    summary = str(response["spoken_summary"])
    assert "uncertain" in summary.lower()
    assert "can hold" not in summary.lower()
    assert model.spoken_texts == [summary]


def test_gate_marks_summary_spoken_and_final_payload_logs_fields():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    gate.mark_summary_spoken()
    gate.mark_finished("completed")
    payload = gate.final_payload()
    assert payload["final_status"] == "confirmed"
    assert payload["summary_text"] == decision.summary_text
    assert payload["summary_spoken"] is True
    assert payload["end_reason"] == "completed"
    assert payload["tool_results"] == [
        {
            "tool_status": "confirmed",
            "tool_status_valid": True,
            "hold": True,
            "hold_valid": True,
            "evidence_quote_present": True,
            "classifier_status": "confirmed",
            "classifier_hold": "agreed",
            "classifier_error": None,
            "veto_reason": None,
            "evidence_ok": True,
            "gate_reason": "agreed",
        }
    ]
    assert json.dumps(payload)


def test_tool_result_evidence_must_match_the_transcript():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    mismatched = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock and ready for pickup.",
        True,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    assert mismatched.final_status == InquiryStatus.UNCERTAIN
    assert mismatched.gate_reason == "evidence_mismatch"
    exact = gate.record_stock_result(
        "confirmed",
        "we have it in stock",
        True,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    assert exact.final_status == InquiryStatus.CONFIRMED


def test_extractor_ignores_a_hold_answer_when_checking_stock_transcript():
    transcript = [
        TranscriptTurn(speaker="callee", text="Yes, we have it in stock.", lang="en-US"),
        TranscriptTurn(
            speaker="callee", text="Yes, we can hold one for two hours.", lang="en-US"
        ),
    ]
    out = extract_evidence(
        transcript, caller_lang="en-US", classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock.")
    )
    assert out.status == InquiryStatus.CONFIRMED


def test_unpunctuated_realtime_transcript_still_confirms_the_real_call_turn():
    transcript = (
        "I'm Oh um hi just you know calling on behalf of Bindlebutt as an AI assistant "
        "I should mention this is strictly a test simulation not a real store inquiry "
        "but um for this test yes we have it in stock and ready for pickup today"
    )
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(transcript, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        transcript,
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote=transcript),
    )
    assert decision.classifier_status == ClassifierStock.CONFIRMED
    assert decision.agreement is True
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.summary_text is not None
    assert "Trail Shoes in stock" in decision.summary_text


def test_unpunctuated_not_in_stock_stays_uncertain_and_never_confirms():
    transcript = (
        "not in stock right now sorry we do not carry that item please try another store "
        "next tuesday maybe"
    )
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn(transcript, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        transcript,
        True,
        classifier=verdict("not_in_stock", "not_asked"),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.agreement is False


def test_realtime_evidence_quote_with_period_only_after_assistant_confirms():
    quote = (
        "I know, um, hi, just, you know, calling on behalf of Bindlibut as an AI "
        "assistant. I should mention this is strictly a test simulation, not a real "
        "store inquiry, but, um, for this test, yes, we have it in stock and ready "
        "for pickup today."
    )
    out = extract_evidence(
        [TranscriptTurn(speaker="callee", text=quote, lang="en-US")],
        caller_lang="en-US",
        classifier=verdict("confirmed", "agreed", evidence_quote=quote),
    )
    assert out.status == InquiryStatus.CONFIRMED
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(quote, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        quote,
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote=quote),
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.agreement is True


@pytest.mark.parametrize(
    ("hold_answer", "expected_summary_phrase"),
    [
        ("Yes.", "can hold one for two hours"),
        ("Sure.", "can hold one for two hours"),
        ("Of course.", "can hold one for two hours"),
        ("Yes, no problem.", "can hold one for two hours"),
        ("Sure, we can hold one.", "can hold one for two hours"),
        ("네.", "보류할 수 있습니다"),
        ("네, 가능해요.", "보류할 수 있습니다"),
        ("はい。", "お取り置き可能です"),
        ("はい、大丈夫です。", "お取り置き可能です"),
    ],
)
def test_clear_hold_answers_count_as_hold_agreed(hold_answer, expected_summary_phrase):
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
    assert first.final_status == InquiryStatus.CONFIRMED
    assert first.needs_hold_question is True
    assert first.summary_text is None
    assert gate.awaiting_hold_answer is True

    gate.record_callee_turn(hold_answer)
    done = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert done.final_status == InquiryStatus.CONFIRMED, done
    assert done.agreement is True
    assert done.hold is True
    assert done.hold_resolved is True
    assert done.needs_hold_question is False
    assert done.summary_text is not None
    assert expected_summary_phrase in done.summary_text
    assert done.tool_response()["next_action"] == "say_goodbye_and_finish_call"


def test_hold_answers_must_match_tool_and_hold_retraction_fails_closed():
    mismatch = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    mismatch.record_callee_turn("Yes, we have it in stock.")
    mismatch.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    mismatch.record_callee_turn("Yes.")
    decision = mismatch.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        False,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.gate_reason == "hold_disagreement"

    declined = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    declined.record_callee_turn("Yes, we have it in stock.")
    declined.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    declined.record_callee_turn("No, we can't hold it.")
    no_hold = declined.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        False,
        classifier=verdict("confirmed", "declined", evidence_quote="Yes, we have it in stock."),
    )
    assert no_hold.final_status == InquiryStatus.CONFIRMED
    assert no_hold.hold is False
    assert no_hold.summary_text is not None
    assert "cannot hold" in no_hold.summary_text

    retracted = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    retracted.record_callee_turn("Yes, we have it in stock.")
    retracted.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    retracted.record_callee_turn("Actually no, it's sold out.")
    gone = retracted.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert gone.final_status == InquiryStatus.UNCERTAIN
    assert gone.gate_reason == "retraction"
    assert gone.summary_text is not None
    assert "uncertain" in gone.summary_text.lower()


def test_stale_transcript_race_fails_closed():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn("Yes, we have it in stock.", language="en-US")
    waiting = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Yes, we have it in stock."),
    )
    assert waiting.needs_hold_question is True
    raced = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert raced.final_status == InquiryStatus.UNCERTAIN
    assert raced.gate_reason == "stale_transcript"
    assert raced.summary_text is not None
    assert "uncertain" in raced.summary_text.lower()

    direct = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    direct.record_callee_turn("Yes, we have it in stock.", language="en-US")
    stale = direct.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        stale_transcript=True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert stale.final_status == InquiryStatus.UNCERTAIN
    assert stale.gate_reason == "stale_transcript"


def test_greeting_or_preamble_reasks_once_then_ends_uncertain():
    assert MAX_STOCK_REASKS == 1
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn("Hello?", language="en-US")
    first = gate.record_stock_result(
        "uncertain",
        "Hello?",
        None,
        classifier=verdict("uncertain", "unclear"),
    )
    assert first.final_status == InquiryStatus.UNCERTAIN
    assert first.reask is True
    assert first.summary_text is None
    assert first.tool_response()["next_action"] == "ask_stock_question"
    assert gate.reask_count == 1
    assert gate.final_decision is None

    gate.record_callee_turn("Demo Store, how can I help you?", language="en-US")
    second = gate.record_stock_result(
        "uncertain",
        "Demo Store, how can I help you?",
        None,
        classifier=verdict("uncertain", "unclear"),
    )
    assert second.final_status == InquiryStatus.UNCERTAIN
    assert second.reask is False
    assert second.summary_text is not None
    assert second.tool_response()["next_action"] == "say_goodbye_and_finish_call"

    after_reask = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    after_reask.record_callee_turn("Hello?", language="en-US")
    assert (
        after_reask.record_stock_result(
            "uncertain",
            "Hello?",
            None,
            classifier=verdict("uncertain", "unclear"),
        ).reask
        is True
    )
    after_reask.record_callee_turn("Yes, we have it in stock.", language="en-US")
    answered = after_reask.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote="Hello?"),
    )
    assert answered.final_status == InquiryStatus.CONFIRMED
    assert answered.needs_hold_question is True


def test_finish_call_refuses_until_gated_summary_spoken_unless_near_cap():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn("Yes, we have it in stock.", language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    assert decision.summary_text is not None
    refused = gate.request_finish("completed")
    assert refused == {
        "ok": False,
        "error": "summary_not_spoken",
        "summary_spoken": False,
    }
    assert gate.finished is False
    gate.mark_summary_spoken()
    assert gate.request_finish("completed")["ok"] is True
    assert gate.finished is True

    near_cap = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    near_cap.record_callee_turn("Yes, we have it in stock.", language="en-US")
    near_cap.record_stock_result(
        "confirmed",
        "Yes, we have it in stock.",
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote="Yes, we have it in stock."),
    )
    allowed = near_cap.request_finish("max_duration", near_cap=True)
    assert allowed["ok"] is True
    assert near_cap.finished is True


def test_weak_evidence_quote_is_rejected():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("We have it in stock.", language="en-US")
    weak = gate.record_stock_result(
        "confirmed",
        "e",
        True,
        classifier=verdict("confirmed", "not_asked", evidence_quote="We have it in stock."),
    )
    assert weak.final_status == InquiryStatus.UNCERTAIN
    assert weak.gate_reason == "evidence_too_weak"
    exact = gate.record_stock_result(
        "confirmed",
        "we have it in stock",
        True,
        classifier=verdict("confirmed", "not_asked", evidence_quote="We have it in stock."),
    )
    assert exact.final_status == InquiryStatus.CONFIRMED


def test_evidence_check_tolerates_minor_asr_differences():
    transcript = (
        "I know, um, hi, just, you know, calling on behalf of Bindlibot as an AI assistant. "
        "I should mention this is strictly a test simulation, not a real store inquiry, "
        "but, um, for this test, yes, we have it in stock and ready for pickup today."
    )
    model_quote = (
        "Oh, um, hi, just, you know, calling on behalf of Bindlebutt as an AI assistant. "
        "I should mention this is strictly a test simulation, not a real store inquiry, "
        "but, um, for this test, yes, we have it in stock and ready for pickup today."
    )
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(transcript, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        model_quote,
        True,
        classifier=verdict("confirmed", "agreed", evidence_quote=transcript),
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.gate_reason == "agreed"


@pytest.mark.parametrize("turn", ["Hello?", "Yes?", "Sure."])
def test_non_answer_classifier_does_not_confirm_with_veto_safe_transcript(turn):
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(turn, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        turn,
        True,
        classifier=verdict("uncertain", "unclear"),
    )
    assert decision.final_status == InquiryStatus.UNCERTAIN


def test_disagreeing_denied_or_uncertain_tool_never_overrides_confirmed_transcript():
    for text in [
        "Yes, we have it in stock.",
        "We have it in stock and ready for pickup today.",
        "네, 재고 있습니다.",
        "はい、在庫あります。",
    ]:
        for tool_status in ("denied", "uncertain"):
            gate = RealtimeJudgeGate(
                JudgeLineConfig(live_mode=True, item="Trail Shoes")
            )
            gate.record_callee_turn(text)
            decision = gate.record_stock_result(
                tool_status,
                text,
                False,
                classifier=verdict("confirmed", "not_asked", evidence_quote=text),
            )
            assert decision.final_status == InquiryStatus.UNCERTAIN, (
                text,
                tool_status,
                decision,
            )


@pytest.mark.parametrize(
    ("transcript", "model_quote"),
    [
        (
            "Yes, we have it in stock and ready for pick-up today.",
            "Yes, we have it in stock and ready for pickup today.",
        ),
        (
            "We have it in-stock right now.",
            "We have it in stock right now.",
        ),
        (
            "We have Trail-Shoes in stock.",
            "We have Trail Shoes in stock.",
        ),
    ],
)
def test_evidence_check_tolerates_asr_hyphenation(transcript, model_quote):
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(transcript, language="en-US")
    decision = gate.record_stock_result(
        "confirmed",
        model_quote,
        None,
        classifier=verdict("confirmed", "not_asked", evidence_quote=transcript),
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.evidence_ok is True
