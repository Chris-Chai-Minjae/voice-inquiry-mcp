import inspect

import pytest

from voice_inquiry_mcp.adapters import livekit_agent
from voice_inquiry_mcp.adapters.livekit_agent import (
    InquiryJobPayload,
    InquirySessionRuntime,
    LiveKitAgentConfig,
)
from voice_inquiry_mcp.judge_line import JudgeLineConfig, LoopbackInquiryFlow
from voice_inquiry_mcp.models import InquiryStatus
from voice_inquiry_mcp.sandbox import run_sandbox_call


def _payload(**overrides):
    data = dict(
        session_id="outbound-1",
        target_number="+1-555-0100",
        target_name="Demo Store",
        item="Trail Shoes",
        lang="en-US",
        caller_lang="en-US",
        dry_run=True,
    )
    data.update(overrides)
    return InquiryJobPayload(**data)


def _runtime(**overrides):
    return InquirySessionRuntime(
        payload=_payload(**overrides),
        config=LiveKitAgentConfig(dry_run=True),
    )


@pytest.mark.asyncio
async def test_outbound_finalize_uses_recorded_tool_answer_confirmed():
    runtime = _runtime()
    answer = "Yes, we have it in stock."
    runtime.handle_incoming_audio_text(answer, speaker="callee", timestamp_ms=100)
    runtime.handle_incoming_audio_text(
        "Yes, we can hold one for two hours.", speaker="callee", timestamp_ms=200
    )
    decision = runtime.record_stock_answer(
        "confirmed",
        "agreed",
        "Yes, we can hold one for two hours.",
        "clerk confirmed and agreed to hold",
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    result = await runtime.finalize_result_async(sip_status=200, duration_sec=3.0)
    assert result.status == InquiryStatus.CONFIRMED
    assert result.evidence_quote == "Yes, we can hold one for two hours."
    assert result.follow_up_needed is False


@pytest.mark.asyncio
async def test_outbound_finalize_reports_denied_and_no_tool_call_uncertain():
    runtime = _runtime()
    runtime.handle_incoming_audio_text(
        "Sorry, sold out.", speaker="callee", timestamp_ms=100
    )
    runtime.record_stock_answer("not_in_stock", "not_asked", "Sorry, sold out.", "sold out")
    result = await runtime.finalize_result_async(sip_status=200)
    assert result.status == InquiryStatus.DENIED

    no_call = _runtime(session_id="outbound-2")
    no_call.handle_incoming_audio_text(
        "Yes, we have it in stock.", speaker="callee", timestamp_ms=100
    )
    fallback = no_call.finalize_result(sip_status=200)
    assert fallback.status == InquiryStatus.UNCERTAIN
    assert fallback.follow_up_needed is True


def test_outbound_agent_and_ivr_quotes_only_affect_evidence_match():
    runtime = _runtime()
    ivr_line = "All our trail shoes are in stock this week."
    agent_line = "Great, so you have Trail Shoes in stock. Thank you!"
    runtime.handle_incoming_audio_text(ivr_line, speaker="ivr", timestamp_ms=100)
    runtime.handle_incoming_audio_text("Okay.", speaker="callee", timestamp_ms=150)
    runtime.record_agent_utterance(agent_line, playback_completed=True, timestamp_ms=200)

    for quote in (ivr_line, agent_line):
        decision = runtime.record_stock_answer(
            "confirmed", "agreed", quote, "quote not from clerk"
        )
        assert decision.final_status == InquiryStatus.CONFIRMED
        assert decision.evidence_match is False

    verdict = runtime.finalize_result(sip_status=200)
    assert verdict.status == InquiryStatus.CONFIRMED


def test_outbound_invalid_tool_schema_and_stale_fail_closed():
    runtime = _runtime()
    runtime.handle_incoming_audio_text(
        "Yes, we have it in stock.", speaker="callee", timestamp_ms=100
    )
    invalid = runtime.record_stock_answer(
        "confirmed", "conditional", "Yes, we have it in stock.", "bad hold enum"
    )
    assert invalid.final_status == InquiryStatus.UNCERTAIN
    assert invalid.gate_reason == "invalid_arguments"

    stale = runtime.record_stock_answer(
        "confirmed",
        "agreed",
        "Yes, we have it in stock.",
        "stale",
        stale_transcript=True,
    )
    assert stale.final_status == InquiryStatus.UNCERTAIN
    assert stale.gate_reason == "stale_transcript"

    mismatch = runtime.record_stock_answer(
        "confirmed", "agreed", "yeah we got some", "paraphrased"
    )
    assert mismatch.final_status == InquiryStatus.CONFIRMED
    assert mismatch.evidence_match is False

    before_clerk = _runtime(session_id="outbound-before-clerk")
    before_clerk.record_agent_utterance(
        "Do you have Trail Shoes in stock?", playback_completed=True, timestamp_ms=100
    )
    early = before_clerk.record_stock_answer(
        "confirmed", "agreed", "Yes", "before clerk spoke"
    )
    assert early.final_status == InquiryStatus.UNCERTAIN
    assert early.gate_reason == "no_clerk_turn"


def test_outbound_evidence_normalizes_punctuation_nfkc_and_whitespace():
    runtime = _runtime(lang="ja-JP", caller_lang="ja-JP")
    runtime.handle_incoming_audio_text(
        "はい、在庫がございます。", speaker="callee", timestamp_ms=100
    )
    decision = runtime.record_stock_answer(
        "confirmed", "not_asked", " はい 在庫がございます ", "completed check"
    )
    assert decision.final_status == InquiryStatus.CONFIRMED
    assert decision.evidence_match is True
    assert decision.needs_hold_question is True


def test_sandbox_call_uses_thin_tool_check():
    clean = run_sandbox_call(
        target_number="+15550100",
        item="Trail Shoes",
        outcome="confirmed",
        dry_run=True,
    )
    assert clean.status == InquiryStatus.CONFIRMED

    denied = run_sandbox_call(
        target_number="+15550100",
        item="Trail Shoes",
        outcome="denied",
        dry_run=True,
    )
    assert denied.status == InquiryStatus.DENIED

    uncertain = run_sandbox_call(
        target_number="+15550100",
        item="Trail Shoes",
        outcome="uncertain",
        dry_run=True,
    )
    assert uncertain.status == InquiryStatus.UNCERTAIN


def test_loopback_flow_hold_decline_and_agreement_stay_confirmed():
    flow = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="webrtc-mock-store",
    )
    flow.start()
    flow.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow.observe_callee_text("Please hold while we connect you. [hold music]")
    flow.observe_callee_text("Hello, this is Demo Store speaking.")
    answer = "We don't put items on hold, sorry, store policy."
    summary = flow.observe_callee_text(
        answer,
        tool_result={
            "stock": "confirmed",
            "hold": "declined",
            "evidence_quote": answer,
            "reason": "hold declined",
        },
    )
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.prompt is not None
    assert "cannot hold one" in summary.prompt.text

    agreed = LoopbackInquiryFlow(
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="webrtc-mock-store",
    )
    agreed.start()
    agreed.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    agreed.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    agreed.observe_callee_text("Please hold while we connect you. [hold music]")
    agreed.observe_callee_text("Hello, this is Demo Store speaking.")
    answer2 = "You got it, I'll stash a pair in the back for a couple hours."
    summary2 = agreed.observe_callee_text(
        answer2,
        tool_result={
            "stock": "confirmed",
            "hold": "agreed",
            "evidence_quote": answer2,
            "reason": "hold agreed",
        },
    )
    assert summary2.call_result is not None
    assert summary2.call_result.status == InquiryStatus.CONFIRMED
    assert summary2.prompt is not None
    assert "can hold one" in summary2.prompt.text


@pytest.mark.asyncio
async def test_outbound_realtime_session_deletes_room_at_end(monkeypatch):
    import sys
    import types

    deleted = {"count": 0}

    class _Room:
        def on(self, *_args, **_kwargs):
            return None

    class _Ctx:
        room = _Room()

        async def delete_room(self):
            deleted["count"] += 1

    class _FakeSession:
        def __init__(self, *args, **kwargs):
            self.handlers = {}
            self.input = type(
                "Input", (), {"set_audio_enabled": lambda self, value: None}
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
    livekit_mod.agents = livekit_agents
    monkeypatch.setitem(sys.modules, "livekit", livekit_mod)
    monkeypatch.setitem(sys.modules, "livekit.agents", livekit_agents)
    monkeypatch.setitem(sys.modules, "livekit.agents.inference", inference_mod)
    monkeypatch.setitem(
        sys.modules, "livekit.agents.inference.realtime", realtime_mod
    )

    runtime = _runtime(session_id="outbound-delete-1")
    result = await livekit_agent.run_outbound_realtime_session(
        _Ctx(), runtime, opening=False, max_duration_sec=0.05
    )
    assert result.status == InquiryStatus.UNCERTAIN
    assert deleted["count"] == 1


def test_outbound_runtime_session_wiring_uses_realtime_model_and_thin_gate():
    src = inspect.getsource(livekit_agent.run_outbound_realtime_session)
    assert "outbound_realtime_instructions(runtime_config)" in src
    assert "record_stock_answer" in src
    assert "runtime.record_stock_answer(" in src
    assert "finish_call" in src
    assert "generate_reply(" in src
    assert "RealtimeModel(settings.model" in src
    assert "llm=rt_model" in src
    assert "realtime_audio_output_node" not in src
    assert "tts_node" not in src
    assert "transcription_node" not in src
    assert "reply_required" not in src
    assert "StockAnswerClassifier" not in inspect.getsource(livekit_agent)
    assert "classifier" not in inspect.getsource(livekit_agent.InquirySessionRuntime).lower()
