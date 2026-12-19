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

    async def noop_run(self, *, max_duration_sec=None):
        return self.runtime.request_hangup()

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
    monkeypatch.setattr(livekit_agent.LiveKitMediaBridge, "run_with_duration_cap", noop_run)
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


@pytest.mark.asyncio
async def test_media_bridge_dtmf_whisper_playback_gate_and_timeout():
    from voice_inquiry_mcp.adapters.livekit_agent import LiveKitMediaBridge, dtmf_code_for_digit

    assert dtmf_code_for_digit("0") == 0
    assert dtmf_code_for_digit("9") == 9
    assert dtmf_code_for_digit("*") == 10
    assert dtmf_code_for_digit("#") == 11
    with pytest.raises(ValueError):
        dtmf_code_for_digit("A")

    dtmf_calls: list[tuple[int, str]] = []
    data_packets: list[bytes] = []
    disconnected = {"count": 0}
    spoken: list[str] = []

    class FakeParticipant:
        async def publish_dtmf(self, code: int, digit: str) -> None:
            dtmf_calls.append((code, digit))

        async def publish_data(self, data: bytes, reliable: bool = True) -> None:
            data_packets.append(data)

    class FakeRoom:
        def __init__(self) -> None:
            self.local_participant = FakeParticipant()
            self.handlers = {}

        def on(self, event: str, fn) -> None:
            self.handlers[event] = fn

        async def delete_room(self) -> None:
            disconnected["count"] += 1

    payload = InquiryJobPayload(
        session_id="bridge-1",
        target_number="+1-555-0100",
        target_name="Demo Store",
        item="Trail Shoes",
        lang="en-US",
        dry_run=True,
    )
    cfg = LiveKitAgentConfig(allowlist=("+1-555-0100",), dry_run=True, max_duration_sec=1)
    rt = InquirySessionRuntime(payload=payload, config=cfg)
    room = FakeRoom()

    async def fake_speak(text: str) -> None:
        spoken.append(text)
        # Playback completion event arrives after TTS finishes.
        await bridge.handle_agent_speech_completed()

    bridge = LiveKitMediaBridge(runtime=rt, room=room, speak_fn=fake_speak)
    bridge.attach_room_listeners()
    assert "data_received" in room.handlers
    assert "participant_disconnected" in room.handlers

    # IVR speech triggers RFC 4733 DTMF publish automatically.
    _, decision = await bridge.handle_user_speech(
        "Press 1 for store inventory, or 2 for hours.",
        timestamp_ms=100,
    )
    assert decision is not None and decision.digit == "1"
    assert dtmf_calls == [(1, "1")]

    # Data packet whisper + manual DTMF.
    w_ack = await bridge.handle_data_packet(
        json.dumps({"type": "whisper_to_call", "instruction": "Ask about 2 hour hold"})
    )
    assert w_ack["ok"] is True
    assert w_ack["status"] == "queued"

    d_ack = await bridge.handle_data_packet(
        json.dumps({"type": "send_dtmf", "digit": "#", "reason": "Confirm extension"})
    )
    assert d_ack["ok"] is True
    assert dtmf_calls[-1] == (11, "#")

    # Disconnect is blocked before farewell completes playback when no speak_fn is attached.
    bridge_no_tts = LiveKitMediaBridge(runtime=rt, room=room)
    rt.record_agent_utterance("Thank you, goodbye!", playback_completed=False, timestamp_ms=500)
    blocked = await bridge_no_tts.gated_disconnect(reason="early_end")
    assert blocked.allowed is False
    assert disconnected["count"] == 0

    # Marking playback completed unblocks gated disconnect.
    await bridge.handle_agent_speech_completed()
    rt.etiquette.post_farewell_wait_sec = 0.0
    allowed = await bridge.gated_disconnect(reason="completed")
    assert allowed.allowed is True
    assert disconnected["count"] == 1
    assert data_packets


@pytest.mark.asyncio
async def test_media_bridge_timeout_attempts_farewell_and_remote_hangup():
    from voice_inquiry_mcp.adapters.livekit_agent import LiveKitMediaBridge

    spoken: list[str] = []
    disconnected = {"count": 0}

    payload = InquiryJobPayload(
        session_id="timeout-1",
        target_number="+1-555-0100",
        lang="en-US",
        dry_run=True,
    )
    rt = InquirySessionRuntime(payload=payload)
    rt.etiquette.post_farewell_wait_sec = 0.0

    async def fake_speak(text: str) -> None:
        spoken.append(text)
        await bridge.handle_agent_speech_completed()

    async def fake_disconnect() -> None:
        disconnected["count"] += 1

    bridge = LiveKitMediaBridge(runtime=rt, speak_fn=fake_speak, disconnect_fn=fake_disconnect)
    decision = await bridge.run_with_duration_cap(max_duration_sec=0.05)
    assert decision.allowed is True
    assert len(spoken) == 1
    assert disconnected["count"] == 1
    assert bridge.disconnect_reason == "max_duration_timeout"

    # Remote hangup bypasses farewell wait immediately.
    rt2 = InquirySessionRuntime(payload=payload)
    disconnected2 = {"count": 0}

    async def fake_disconnect2() -> None:
        disconnected2["count"] += 1

    bridge2 = LiveKitMediaBridge(runtime=rt2, disconnect_fn=fake_disconnect2)
    remote_dec = await bridge2.handle_remote_hangup()
    assert remote_dec.bypassed_by_remote_hangup is True
    assert disconnected2["count"] == 1
