import json

import pytest

from voice_inquiry_mcp.extractor import extract_evidence
from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.judge_realtime import (
    FINISH_CALL_TOOL,
    REALTIME_MODEL,
    REALTIME_TRANSCRIPTION_MODEL,
    RECORD_STOCK_RESULT_TOOL,
    RealtimeJudgeGate,
    RealtimeVoiceSettings,
    fixed_opening_text,
    normalize_tool_hold,
    opening_speech_instruction,
    summary_speech_instruction,
    normalize_tool_status,
    realtime_instructions,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from test_judge_honesty_table import CASES, REAL_CALL_TURN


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
    assert opening_speech_instruction(opening) == (
        "Say exactly this fixed AI-assistant disclosure and stock question, word for word, "
        f"then stop: {opening}"
    )
    summary = "Here is the result: Demo Store has Trail Shoes in stock."
    assert summary_speech_instruction(summary) == (
        "Say exactly this gated one-sentence stock result, word for word, then stop: "
        f"{summary}"
    )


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


def test_real_call_turn_is_confirmed_and_hold_is_resolved_by_tool():
    gate = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        caller_lang="en-US",
    )
    gate.record_callee_turn(REAL_CALL_TURN, language="en-US")
    pending = gate.record_stock_result("confirmed", REAL_CALL_TURN, None)
    assert pending.final_status == InquiryStatus.CONFIRMED
    assert pending.extractor_status == InquiryStatus.CONFIRMED
    assert pending.agreement is True
    assert pending.needs_hold_question is True
    assert pending.summary_text is None
    assert pending.tool_response()["next_action"] == "ask_hold_question"
    assert gate.final_decision is None

    hold_turn = "Yes, we can hold one for two hours."
    gate.record_callee_turn(hold_turn, language="en-US")
    done = gate.record_stock_result("confirmed", REAL_CALL_TURN, True)
    assert done.final_status == InquiryStatus.CONFIRMED
    assert done.hold is True
    assert done.hold_resolved is True
    assert done.needs_hold_question is False
    assert done.summary_text is not None
    assert "Trail Shoes in stock" in done.summary_text
    assert "can hold one for two hours" in done.summary_text
    assert done.summary_lang == "en-US"
    response = done.tool_response()
    assert response["spoken_summary"] == done.summary_text
    assert response["summary_source"] == "gated_result"
    assert response["next_action"] == "say_goodbye_and_finish_call"


def test_hold_declined_keeps_confirmed_stock_without_hold_claim():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    gate.record_callee_turn("No, we can't hold it.")
    decision = gate.record_stock_result(
        "confirmed", "Yes, we have it in stock.", False
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.hold is False
    assert decision.summary_text is not None
    assert "cannot hold" in decision.summary_text
    assert decision.tool_response()["spoken_summary"] == decision.summary_text


def test_late_stock_retraction_on_hold_turn_becomes_uncertain():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes.")
    gate.record_callee_turn("Actually no, it's sold out.")
    decision = gate.record_stock_result("confirmed", "Yes.", True)
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.gate_reason == "retraction"
    assert decision.agreement is False
    assert decision.summary_text is not None
    assert "uncertain" in decision.summary_text.lower()
    assert decision.tool_response()["final_status"] == "uncertain"


@pytest.mark.parametrize(
    ("transcript", "tool_status", "tool_quote", "hold"),
    [
        (
            ["Yes, we have it in stock."],
            "denied",
            "Yes, we have it in stock.",
            None,
        ),
        (
            ["Yes, we have it in stock."],
            "uncertain",
            "Yes, we have it in stock.",
            None,
        ),
        (
            ["Sorry, that item is sold out."],
            "confirmed",
            "Sorry, that item is sold out.",
            None,
        ),
        (
            ["I think we have it in stock."],
            "confirmed",
            "I think we have it in stock.",
            None,
        ),
        (
            ["Yes?"],
            "confirmed",
            "Yes?",
            None,
        ),
        (
            ["Yes.", "Actually no, it's sold out."],
            "confirmed",
            "Yes.",
            False,
        ),
        (
            ["Yes, we have it in stock."],
            "confirmed",
            "we don't have it",
            False,
        ),
        (
            ["Yes, we have it in stock."],
            "confirmed",
            "",
            False,
        ),
        (
            ["Yes, we have it in stock."],
            "maybe",
            "Yes, we have it in stock.",
            False,
        ),
        (
            ["Yes, we have it in stock."],
            "confirmed",
            "Yes, we have it in stock.",
            "bogus",
        ),
    ],
)
def test_tool_disagreement_or_invalid_tool_result_becomes_uncertain(
    transcript,
    tool_status,
    tool_quote,
    hold,
):
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    for turn in transcript:
        gate.record_callee_turn(turn)
    decision = gate.record_stock_result(tool_status, tool_quote, hold)
    assert decision.final_status == InquiryStatus.UNCERTAIN
    assert decision.summary_text is not None
    assert decision.follow_up_needed is True
    assert decision.tool_response()["final_status"] == "uncertain"


def test_adversarial_table_as_tool_results_never_false_confirms():
    for text, lang, expected in CASES:
        gate = RealtimeJudgeGate(
            JudgeLineConfig(live_mode=True, item="Trail Shoes"),
            caller_lang=lang,
        )
        gate.record_callee_turn(text, language=lang)
        decision = gate.record_stock_result("confirmed", text, False)
        if expected.startswith("confirmed"):
            assert decision.final_status == InquiryStatus.CONFIRMED, (text, decision)
        else:
            assert decision.final_status != InquiryStatus.CONFIRMED, (text, decision)
            assert decision.final_status == InquiryStatus.UNCERTAIN
        if decision.summary_text is not None:
            assert decision.tool_response()["summary_source"] == "gated_result"
            assert decision.tool_response()["spoken_summary"] == decision.summary_text


def test_adversarial_table_denied_tool_result_cannot_override_confirmed_transcript():
    for text, lang, expected in CASES:
        if not expected.startswith("confirmed"):
            continue
        gate = RealtimeJudgeGate(
            JudgeLineConfig(live_mode=True, item="Trail Shoes"),
            caller_lang=lang,
        )
        gate.record_callee_turn(text, language=lang)
        decision = gate.record_stock_result("denied", text, False)
        assert decision.final_status == InquiryStatus.UNCERTAIN, (text, decision)


def test_korean_and_japanese_summaries_use_the_caller_language():
    ko = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes", store_name="Demo Store"),
        caller_lang="ko-KR",
    )
    ko.record_callee_turn("네, 재고 있습니다.", language="ko-KR")
    ko.record_callee_turn("네, 두 시간 동안 보류할 수 있습니다.", language="ko-KR")
    ko_decision = ko.record_stock_result("confirmed", "네, 재고 있습니다.", True)
    assert ko_decision.final_status == InquiryStatus.CONFIRMED
    assert ko_decision.summary_lang == "ko-KR"
    assert ko_decision.summary_text is not None
    assert "보류할 수 있습니다" in ko_decision.summary_text

    ja = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item="Trail Shoes", store_name="Demo Store"),
        caller_lang="ja-JP",
    )
    ja.record_callee_turn("はい、在庫あります。", language="ja-JP")
    ja_decision = ja.record_stock_result("confirmed", "はい、在庫あります。", None)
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
        decision = gate.record_stock_result("confirmed", turns[-1], False)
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
            decision = self.gate.record_stock_result(status, quote, hold)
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
    assert payload["summary_spoken"] is False or payload["summary_spoken"] is True
    assert payload["end_reason"] == "completed"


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
    decision = gate.record_stock_result("confirmed", "Yes, we have it in stock.", True)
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
        }
    ]
    assert json.dumps(payload)


def test_tool_result_evidence_must_match_the_transcript():
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True))
    gate.record_callee_turn("Yes, we have it in stock.")
    mismatched = gate.record_stock_result(
        "confirmed", "Yes, we have it in stock and ready for pickup.", True
    )
    assert mismatched.final_status == InquiryStatus.UNCERTAIN
    assert mismatched.gate_reason == "evidence_mismatch"
    exact = gate.record_stock_result("confirmed", "we have it in stock", True)
    assert exact.final_status == InquiryStatus.CONFIRMED


def test_extractor_ignores_a_hold_answer_when_checking_stock_transcript():
    transcript = [
        TranscriptTurn(speaker="callee", text="Yes, we have it in stock.", lang="en-US"),
        TranscriptTurn(
            speaker="callee", text="Yes, we can hold one for two hours.", lang="en-US"
        ),
    ]
    out = extract_evidence(transcript, caller_lang="en-US")
    assert out.status == InquiryStatus.CONFIRMED


def test_unpunctuated_realtime_transcript_still_confirms_the_real_call_turn():
    transcript = (
        "I'm Oh um hi just you know calling on behalf of Bindlebutt as an AI assistant "
        "I should mention this is strictly a test simulation not a real store inquiry "
        "but um for this test yes we have it in stock and ready for pickup today"
    )
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(transcript, language="en-US")
    decision = gate.record_stock_result("confirmed", transcript, True)
    assert decision.extractor_status == InquiryStatus.CONFIRMED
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
    decision = gate.record_stock_result("confirmed", transcript, True)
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
    )
    assert out.status == InquiryStatus.CONFIRMED
    gate = RealtimeJudgeGate(JudgeLineConfig(live_mode=True, item="Trail Shoes"))
    gate.record_callee_turn(quote, language="en-US")
    decision = gate.record_stock_result("confirmed", quote, True)
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.agreement is True
