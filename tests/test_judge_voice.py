"""Tests for the realtime-free parts of the judge voice runtime."""

import inspect
import json

import pytest

from voice_inquiry_mcp import judge_voice
from voice_inquiry_mcp.judge_line import (
    JUDGE_LEDGER_SALT_DEFAULT,
    JudgeLineConfig,
    LoopbackInquiryFlow,
    LoopbackStage,
)
from voice_inquiry_mcp.judge_voice import (
    _ledger_salt_is_valid,
    _redact_for_log,
    _run_loopback_inquiry,
    _run_realtime_judge,
    check_loopback_target,
    live_entrypoint,
)
from voice_inquiry_mcp.models import InquiryStatus


@pytest.mark.parametrize(
    "raw",
    [
        "(415) 555-1212",
        "415.555.1212",
        "555-1212",
        "４１５－５５５－１２１２",
        "０９０−１２３４−５６７８",
        "+1 415 555 1212",
        "010-1234-5678",
    ],
)
def test_redact_for_log_masks_phone_formats(raw):
    redacted = _redact_for_log(f"caller said {raw} thanks")
    assert raw not in redacted
    assert "<number>" in redacted


def test_redact_for_log_keeps_short_numbers():
    assert _redact_for_log("limited to 2 hours") == "limited to 2 hours"
    assert _redact_for_log("price 1,000") == "price 1,000"


@pytest.mark.parametrize(
    ("salt", "valid"),
    [
        ("", False),
        ("   ", False),
        (None, False),
        (JUDGE_LEDGER_SALT_DEFAULT, False),
        ("production-salt-8f2a", True),
    ],
)
def test_ledger_salt_must_not_be_public_default(salt, valid):
    assert _ledger_salt_is_valid(salt) is valid


def test_config_from_env_does_not_fall_back_to_public_ledger_salt(monkeypatch):
    monkeypatch.delenv("JUDGE_LINE_LEDGER_SALT", raising=False)
    assert JudgeLineConfig.from_env().ledger_salt == ""
    monkeypatch.setenv("JUDGE_LINE_LEDGER_SALT", "unique-prod-salt")
    assert JudgeLineConfig.from_env().ledger_salt == "unique-prod-salt"


def test_judge_voice_uses_the_realtime_model_voice_not_code_speech():
    src = inspect.getsource(judge_voice)
    assert "realtime_audio_output_node" not in src
    assert "def tts_node" not in src
    assert "def transcription_node" not in src
    assert "Agent.default.tts_node" not in src
    assert "gated_tts_node" not in src
    assert "gated_transcription_node" not in src
    assert "CodeSpeechWhitelist" not in src
    assert "tts_text_dropped" not in src
    assert "transcript_text_dropped" not in src
    assert "reply_required" not in src
    assert "StockAnswerClassifier" not in src
    assert "classifier.classify" not in src
    assert "realtime_instructions(config)" in src
    assert "outbound_realtime_instructions(config)" in src
    assert "generate_reply(" in src
    assert "llm=rt_model" in src
    assert "record_stock_answer" in src
    assert "finish_call" in src
    judge_src = inspect.getsource(judge_voice._run_realtime_judge)
    assert "session.say(" not in judge_src
    assert "elevenlabs" not in judge_src
    assert "classifier" not in judge_src.lower()


def test_judge_voice_logs_tool_gate_summary_and_speech_events():
    src = inspect.getsource(judge_voice)
    assert '"tool_result"' in src
    assert '"gate_decision"' in src
    assert '"summary_spoken"' in src
    assert "summary_matches_result=True" in src
    assert '"assistant_speech"' in src
    assert 'source="model"' in src
    assert '"final_result"' in src
    assert "summary_spoken=gate.summary_spoken" in src
    assert "recorded_stock=payload.get(\"recorded_stock\")" in src
    assert "silence_timeout_sec" in src
    assert "remaining_silence <= 0" in src


def test_loopback_records_actual_assistant_farewell_not_scripted():
    src = inspect.getsource(judge_voice._run_loopback_inquiry)
    assert "assistant_texts.append(clean)" in src
    assert "spoken_farewell = assistant_texts[-1]" in src
    assert "record_agent_turn(spoken_farewell, playback_completed=True)" in src
    assert "record_agent_turn(flow.script.farewell" not in src
    assert '"assistant_speech"' in src


def test_await_transcript_sync_is_reexported():
    assert judge_voice.await_transcript_sync.__name__ == "await_transcript_sync"


@pytest.mark.asyncio
async def test_realtime_judge_refuses_to_start_with_missing_or_default_salt(caplog):
    for salt in ("", JUDGE_LEDGER_SALT_DEFAULT):
        cfg = JudgeLineConfig(live_mode=True, ledger_salt=salt)
        with caplog.at_level("INFO", logger="voice-inquiry-mcp.judge-voice"):
            await _run_realtime_judge(object(), cfg, "+15550101")
    reasons = [
        getattr(record, "reason", None)
        for record in caplog.records
        if getattr(record, "judge_event", "") == "guard_denied"
    ]
    assert reasons.count("ledger_salt_missing_or_default") == 2


def test_check_loopback_target_allowlists_only_the_judge_number():
    cfg = JudgeLineConfig(live_mode=True, judge_number="+15550100")
    allowed = check_loopback_target(cfg, "+1-555-0100")
    assert allowed.allowed is True
    assert allowed.dry_run is False
    blocked = check_loopback_target(cfg, "+15550101")
    assert blocked.allowed is False
    assert blocked.rule_triggered == "allowlist_required"

    no_judge = check_loopback_target(
        JudgeLineConfig(live_mode=True, judge_number=""),
        "+15550100",
    )
    assert no_judge.allowed is False

    dry = check_loopback_target(cfg, "+15550100")
    assert dry.allowed is True
    dry_default = check_loopback_target(
        JudgeLineConfig(judge_number="+15550100"),
        "+15550100",
    )
    assert dry_default.dry_run is True


def test_loopback_flow_uses_the_shared_thin_check():
    cfg = JudgeLineConfig(
        live_mode=True,
        item="Trail Shoes",
        store_name="Demo Store",
        hold_hours=2,
    )
    flow = LoopbackInquiryFlow(
        config=cfg,
        target_number="+15550100",
        clock=lambda: 1000.0,
        start_time=1000.0,
    )
    assert flow.start().stage == LoopbackStage.IVR_NAVIGATION

    first = flow.observe_callee_text(
        "Welcome to Demo Store. Press 1 for store inventory, or 2 for store hours."
    )
    assert first.dtmf_digit == "1"
    second = flow.observe_callee_text(
        "Press 2 to speak with product staff, or 0 for operator."
    )
    assert second.dtmf_digit == "2"
    assert [step.digit_sent for step in flow.ivr.path] == ["1", "2"]

    hold = flow.observe_callee_text(
        "Please hold while we connect you to an associate. [hold music]"
    )
    assert hold.stage == LoopbackStage.HOLD
    assert hold.suppress_speech is True

    resumed = flow.observe_callee_text(
        "Hello, this is Demo Store speaking. How can I help you today?"
    )
    assert resumed.stage == LoopbackStage.AWAIT_ANSWER
    assert resumed.resumed is True
    assert resumed.prompt is not None
    assert "in stock" in resumed.prompt.text
    assert "hold one" in resumed.prompt.text

    answer = "Yes, we have it in stock and we can hold one for two hours."
    summary = flow.observe_callee_text(
        answer,
        tool_result={
            "stock": "confirmed",
            "hold": "agreed",
            "evidence_quote": answer,
            "reason": "ok",
        },
    )
    assert summary.stage == LoopbackStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.call_result.ivr_path[0].digit_sent == "1"
    assert summary.call_result.ivr_path[1].digit_sent == "2"
    assert "can hold one for two hours" in summary.prompt.text

    farewell = flow.on_summary_playback_completed()
    assert farewell.kind == "farewell"
    decision = flow.on_farewell_playback_completed()
    assert decision.allowed is True
    assert decision.wait_sec == 1.0
    assert flow.stage == LoopbackStage.ENDED
    assert flow.call_result.etiquette_verified is True


def test_loopback_flow_without_tool_call_and_with_tool_evidence_failure_are_uncertain():
    flow = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="+15550100",
    )
    flow.start()
    flow.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow.observe_callee_text("Please hold while we connect you. [hold music]")
    flow.observe_callee_text("Hello, this is Demo Store speaking.")
    summary = flow.observe_callee_text("Yes, we have it in stock.")
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.UNCERTAIN
    assert summary.prompt is not None
    assert "uncertain" in summary.prompt.text.lower()

    flow2 = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="+15550100",
    )
    flow2.start()
    flow2.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow2.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow2.observe_callee_text("Please hold while we connect you. [hold music]")
    flow2.observe_callee_text("Hello, this is Demo Store speaking.")
    answer = "We don't put items on hold, sorry, store policy."
    summary2 = flow2.observe_callee_text(
        answer,
        tool_result={
            "stock": "confirmed",
            "hold": "declined",
            "evidence_quote": answer,
            "reason": "hold declined",
        },
    )
    assert summary2.call_result is not None
    assert summary2.call_result.status == InquiryStatus.CONFIRMED
    assert "cannot hold one" in summary2.prompt.text

    flow3 = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="+15550100",
    )
    flow3.start()
    flow3.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow3.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow3.observe_callee_text("Please hold while we connect you. [hold music]")
    flow3.observe_callee_text("Hello, this is Demo Store speaking.")
    answer3 = "You got it, I'll stash a pair in the back for a couple hours."
    summary3 = flow3.observe_callee_text(
        answer3,
        tool_result={
            "stock": "confirmed",
            "hold": "agreed",
            "evidence_quote": answer3,
            "reason": "hold agreed",
        },
    )
    assert summary3.call_result is not None
    assert summary3.call_result.status == InquiryStatus.CONFIRMED
    assert "can hold one for two hours" in summary3.prompt.text


def test_loopback_flow_does_not_claim_hold_without_hold_word():
    flow = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="+15550100",
    )
    flow.start()
    flow.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow.observe_callee_text("Please hold while we connect you. [hold music]")
    flow.observe_callee_text("Hello, this is Demo Store speaking.")
    answer = "Yes, we have it in stock and ready for pickup today."
    summary = flow.observe_callee_text(
        answer,
        tool_result={
            "stock": "confirmed",
            "hold": "not_asked",
            "evidence_quote": answer,
            "reason": "ok",
        },
    )
    assert summary.prompt is not None
    assert "in stock" in summary.prompt.text
    assert "cannot hold" not in summary.prompt.text
    assert "can hold" not in summary.prompt.text
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED


def test_loopback_flow_records_sip_failure_without_redial():
    flow = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True),
        target_number="+15550100",
    )
    update = flow.record_sip_failure(480, "Temporarily Unavailable")
    assert update.stage == LoopbackStage.ENDED
    assert update.call_result is not None
    assert update.call_result.status == InquiryStatus.UNCERTAIN
    assert update.call_result.sip_status == 480
    assert update.call_result.sip_diagnostic is not None
    assert update.call_result.sip_diagnostic.action == "fallback"
    assert update.call_result.sip_diagnostic.retryable is False
    assert update.hangup is not None
    assert update.hangup.allowed is True


@pytest.mark.asyncio
async def test_live_entrypoint_outbound_test_mode_uses_runtime_without_dialing(
    monkeypatch,
):
    captured = {}

    async def fake_run(ctx, runtime, **kwargs):
        captured["runtime"] = runtime
        captured["room"] = ctx.room.name
        return None

    class _Sip:
        async def create_sip_participant(self, *args, **kwargs):
            raise AssertionError("test-room outbound mode must not dial")

    class _Room:
        name = "outbound-test-room"

    class _Job:
        metadata = json.dumps(
            {
                "mode": "outbound",
                "session_id": "outbound-check-1",
                "target_number": "webrtc-mock-store",
                "target_name": "Demo Store",
                "item": "Trail Shoes",
            }
        )

    class _Ctx:
        job = _Job()
        room = _Room()
        api = type("Api", (), {"sip": _Sip()})()

        async def connect(self):
            return None

    monkeypatch.setenv("JUDGE_LINE_LIVE_MODE", "true")
    monkeypatch.setattr(
        "voice_inquiry_mcp.judge_voice.run_outbound_realtime_session", fake_run
    )
    await live_entrypoint(_Ctx(), role="inquiry")
    assert captured["room"] == "outbound-test-room"
    assert captured["runtime"].payload.session_id == "outbound-check-1"
    assert captured["runtime"].payload.target_number == "webrtc-mock-store"


@pytest.mark.asyncio
async def test_loopback_webrtc_mode_never_calls_create_sip_participant(monkeypatch):
    class _Sip:
        async def create_sip_participant(self, *args, **kwargs):
            raise AssertionError("WebRTC loopback test mode must not dial")

    class _Room:
        name = "loopback-test-room"

        def on(self, *args, **kwargs):
            return None

    class _Ctx:
        room = _Room()
        api = type("Api", (), {"sip": _Sip()})()

        async def delete_room(self, *args):
            return None

    class _FakeSession:
        def __init__(self, *args, **kwargs):
            self.handlers = {}
            self.input = type(
                "I", (), {"set_audio_enabled": lambda self, value: None}
            )()

        def on(self, name, fn):
            self.handlers[name] = fn

        async def start(self, *args, **kwargs):
            return None

        def generate_reply(self, *args, **kwargs):
            return None

        async def aclose(self):
            return None

    class _FakeModel:
        def __init__(self, *args, **kwargs):
            return None

    import sys
    import types

    livekit_agents = types.ModuleType("livekit.agents")
    livekit_agents.Agent = type("Agent", (), {"__init__": lambda self, **kw: None})
    livekit_agents.AgentSession = _FakeSession
    livekit_agents.RunContext = type("RunContext", (), {})
    livekit_agents.function_tool = lambda fn: fn
    realtime_mod = types.ModuleType("livekit.agents.inference.realtime")
    realtime_mod.RealtimeModel = _FakeModel
    inference_mod = types.ModuleType("livekit.agents.inference")
    inference_mod.realtime = realtime_mod
    livekit_mod = types.ModuleType("livekit")
    api_mod = types.ModuleType("livekit.api")
    api_mod.SipCallError = type("SipCallError", (Exception,), {})
    api_mod.CreateSIPParticipantRequest = lambda **kwargs: kwargs
    api_mod.LiveKitAPI = lambda *args, **kwargs: None
    livekit_mod.api = api_mod
    monkeypatch.setitem(sys.modules, "livekit", livekit_mod)
    monkeypatch.setitem(sys.modules, "livekit.agents", livekit_agents)
    monkeypatch.setitem(sys.modules, "livekit.agents.inference", inference_mod)
    monkeypatch.setitem(
        sys.modules, "livekit.agents.inference.realtime", realtime_mod
    )

    config = JudgeLineConfig(
        live_mode=True,
        item="Trail Shoes",
        store_name="Demo Store",
        sip_outbound_trunk_id="",
        max_call_seconds=1,
    )
    await _run_loopback_inquiry(
        _Ctx(),
        config,
        {
            "mode": "loopback",
            "transport": "webrtc",
            "target_number": "webrtc-mock-store",
        },
    )
