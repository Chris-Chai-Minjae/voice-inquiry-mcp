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


@pytest.mark.asyncio
async def test_entrypoint_consumes_quota_only_for_live_calls(monkeypatch: pytest.MonkeyPatch):
    from voice_inquiry_mcp.adapters import livekit_agent
    from voice_inquiry_mcp.safety import PreDialGuard

    captured_calls: list[bool] = []
    shared_guard = PreDialGuard(allowlist=["+1-555-0100"], max_calls_per_hour=1)
    orig_check = shared_guard.check

    def spy_check(number: str, **kwargs):
        captured_calls.append(bool(kwargs.get("consume_quota", False)))
        return orig_check(number, **kwargs)

    monkeypatch.setattr(shared_guard, "check", spy_check)

    def fake_runtime_init(self, payload, config=None, guard=None):
        self.payload = payload
        self.config = config or livekit_agent.LiveKitAgentConfig.from_env()
        self.guard = shared_guard
        self.etiquette = livekit_agent.EtiquetteGate(lang=payload.lang)
        self.hold_detector = livekit_agent.HoldDetector()
        self.whisper = livekit_agent.WhisperManager()
        self.ivr = livekit_agent.IvrNavigator(mode=payload.ivr_mode)
        self.transcript = []
        self.last_safety_check = None

    async def noop_sleep(_sec: float) -> None:
        return None

    class FakeParticipant:
        async def publish_data(self, _data: bytes, reliable: bool = True) -> None:
            return None

    class FakeRoom:
        local_participant = FakeParticipant()

    class FakeJob:
        def __init__(self, metadata: str) -> None:
            self.metadata = metadata

    class FakeCtx:
        def __init__(self, metadata: str) -> None:
            self.job = FakeJob(metadata)
            self.room = FakeRoom()

        async def connect(self) -> None:
            return None

    monkeypatch.setattr(livekit_agent.InquirySessionRuntime, "__init__", fake_runtime_init)
    monkeypatch.setattr(livekit_agent.asyncio, "sleep", noop_sleep)
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.livekit.cloud")
    monkeypatch.setenv("LIVEKIT_API_KEY", "APIkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("LIVEKIT_SIP_OUTBOUND_TRUNK_ID", "ST_test")
    monkeypatch.setenv("VOICE_INQUIRY_ALLOWLIST", "+1-555-0100")

    # Dry-run MUST NOT consume quota.
    monkeypatch.setenv("VOICE_INQUIRY_DRY_RUN", "true")
    await livekit_agent.entrypoint(
        FakeCtx(json.dumps({"session_id": "dry-1", "target_number": "+1-555-0100", "dry_run": True}))
    )
    assert captured_calls[-1] is False
    assert shared_guard.rate_limiter.count_last_hour == 0

    # Live call MUST consume quota; second live call hits rate_limit.
    monkeypatch.setenv("VOICE_INQUIRY_DRY_RUN", "false")
    await livekit_agent.entrypoint(
        FakeCtx(json.dumps({"session_id": "live-1", "target_number": "+1-555-0100", "dry_run": False}))
    )
    assert captured_calls[-1] is True
    assert shared_guard.rate_limiter.count_last_hour == 1

    with pytest.raises(PermissionError, match="rate_limit"):
        await livekit_agent.entrypoint(
            FakeCtx(json.dumps({"session_id": "live-2", "target_number": "+1-555-0100", "dry_run": False}))
        )
