import json

import pytest

from voice_inquiry_mcp.adapters.livekit_agent import (
    DEFAULT_AGENT_NAME,
    InquiryJobPayload,
    InquirySessionRuntime,
    LiveKitAgentConfig,
    room_name_for_session,
)
from voice_inquiry_mcp.models import InquiryStatus, IvrMode


def test_room_name_and_agent_name_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("LIVEKIT_AGENT_NAME", raising=False)
    monkeypatch.delenv("VOICE_INQUIRY_DRY_RUN", raising=False)
    cfg = LiveKitAgentConfig.from_env()
    assert cfg.agent_name == DEFAULT_AGENT_NAME == "voice-inquiry-mcp"
    assert cfg.dry_run is True
    assert cfg.is_ready_for_live_call is False
    assert room_name_for_session("poc 001/abc") == "inquiry-session-poc-001-abc"

    with pytest.raises(ValueError):
        room_name_for_session("   ")


def test_job_payload_parsing_and_validation():
    payload = InquiryJobPayload.from_json(
        json.dumps(
            {
                "session_id": "s123",
                "target_number": "+1-555-0100",
                "target_name": "Demo Store",
                "item": "Trail Shoes",
                "lang": "ko-KR",
                "ivr_mode": "preset",
                "preset_digits": ["1", "2"],
                "dry_run": True,
            }
        )
    )
    assert payload.room_name == "inquiry-session-s123"
    assert payload.ivr_mode == IvrMode.PRESET
    assert payload.preset_digits == ("1", "2")

    with pytest.raises(ValueError):
        InquiryJobPayload.from_json("{}")
    with pytest.raises(ValueError):
        InquiryJobPayload.from_json(json.dumps({"session_id": "s1"}))


def test_runtime_wires_all_guards_offline():
    cfg = LiveKitAgentConfig(
        livekit_url="wss://example.livekit.cloud",
        livekit_api_key="APIkey",
        livekit_api_secret="secret",
        openai_api_key="sk-test",
        sip_outbound_trunk_id="ST_test",
        allowlist=("+1-555-0100",),
        dry_run=True,
    )
    payload = InquiryJobPayload(
        session_id="wire-1",
        target_number="+1-555-0100",
        target_name="Demo Store",
        item="Trail Shoes",
        lang="en-US",
        dry_run=True,
    )
    rt = InquirySessionRuntime(payload=payload, config=cfg)

    # Pre-dial guard allows allowlisted test target.
    check = rt.check_pre_dial()
    assert check.allowed

    # IVR menu step.
    _, ivr_decision = rt.handle_incoming_audio_text(
        "Press 1 for store inventory, or 2 for hours.",
        speaker="ivr",
        timestamp_ms=100,
    )
    assert ivr_decision is not None
    assert ivr_decision.digit == "1"

    # Hold music suppresses speech until pickup greeting.
    hold_tx, _ = rt.handle_incoming_audio_text(
        "Please hold the line. [hold music]",
        is_music=True,
        speaker="ivr",
        timestamp_ms=200,
    )
    assert hold_tx.suppress_speech is True

    resume_tx, _ = rt.handle_incoming_audio_text(
        "Hello, how can I help you?",
        speaker="callee",
        timestamp_ms=300,
    )
    assert resume_tx.resumed_now is True

    # Whisper is injected privately and sanitized from outbound speech.
    rt.queue_whisper("ask about 2 hour hold", timestamp_ms=350)
    note, sanitized = rt.prepare_agent_turn(
        "Could you check Trail Shoes? ask about 2 hour hold please.",
        timestamp_ms=400,
    )
    assert "PRIVATE OPERATOR WHISPER" in note
    assert "ask about 2 hour hold" not in sanitized.lower()

    # Callee confirms stock.
    rt.handle_incoming_audio_text(
        "Yes, we have it in stock and ready for pickup.",
        speaker="callee",
        timestamp_ms=500,
    )

    # EtiquetteGate blocks hangup until farewell finishes playback.
    rt.record_agent_utterance("Great, got it.", playback_completed=True, timestamp_ms=600)
    assert rt.request_hangup().allowed is False

    rt.record_agent_utterance(
        "Thank you very much for your help. Goodbye!",
        playback_completed=False,
        timestamp_ms=700,
    )
    assert rt.request_hangup().allowed is False
    assert rt.request_hangup(playback_completed=True).allowed is True

    result = rt.finalize_result(sip_status=200, duration_sec=12.5)
    assert result.status == InquiryStatus.CONFIRMED
    assert result.etiquette_verified is True
    assert result.dry_run is True
    assert len(result.ivr_path) == 1
    assert "[DRY-RUN]" in result.sms_receipt


def test_runtime_blocks_emergency_number_even_in_dry_run():
    payload = InquiryJobPayload(
        session_id="blocked-1",
        target_number="911",
        dry_run=True,
    )
    rt = InquirySessionRuntime(payload=payload)
    check = rt.check_pre_dial()
    assert not check.allowed
    assert check.rule_triggered == "emergency_number"
