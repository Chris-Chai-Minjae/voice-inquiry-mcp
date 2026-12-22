import pytest

from voice_inquiry_mcp.adapters.sandbox_ivr_agent import (
    SANDBOX_AGENT_NAME,
    SandboxIvrStage,
    SandboxIvrStateMachine,
)
from voice_inquiry_mcp.extractor import extraction_from_gate_outcome
from voice_inquiry_mcp.judge_realtime import evaluate_stock_answer
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn


def test_sandbox_agent_name_is_distinct():
    assert SANDBOX_AGENT_NAME == "voice-inquiry-sandbox-ivr"


@pytest.mark.parametrize("lang", ["en-US", "ko-KR", "ja-JP"])
@pytest.mark.parametrize("outcome", ["confirmed", "denied", "uncertain"])
def test_sandbox_ivr_full_flow_matches_extractor(lang: str, outcome: str):
    machine = SandboxIvrStateMachine(lang=lang, outcome=outcome)  # type: ignore[arg-type]

    t1 = machine.start()
    assert t1.stage == SandboxIvrStage.STAGE_1_MENU
    assert t1.speaker == "ivr"

    t2 = machine.handle_dtmf("1")
    assert t2.stage == SandboxIvrStage.STAGE_2_MENU

    t3 = machine.handle_dtmf("2")
    assert t3.stage == SandboxIvrStage.HOLD_MUSIC
    assert t3.is_music is True

    t4 = machine.advance_hold_to_human()
    assert t4.stage == SandboxIvrStage.HUMAN_GREETING
    assert t4.speaker == "callee"

    t5 = machine.handle_caller_speech("Do you have the item in stock?")
    assert t5.stage == SandboxIvrStage.ANSWERED
    assert t5.speaker == "callee"

    tool_stock = "not_in_stock" if outcome == "denied" else outcome
    turn = TranscriptTurn(speaker="callee", text=t5.text, lang=lang)
    decision = evaluate_stock_answer(
        [turn],
        stock=tool_stock,
        hold="not_asked",
        evidence_quote=t5.text,
        reason="test",
        caller_lang="en-US",
        allow_hold_question=False,
    )
    extracted = extraction_from_gate_outcome(
        decision, [turn], caller_lang="en-US"
    )
    assert extracted.status == InquiryStatus(outcome)

    farewell_text = {
        "en-US": "Thank you, goodbye!",
        "ko-KR": "감사합니다, 안녕히 계세요.",
        "ja-JP": "ありがとうございました。失礼いたします。",
    }[lang]
    t6 = machine.handle_caller_speech(farewell_text)
    assert t6.stage == SandboxIvrStage.ENDED
    assert t6.ended is True


def test_sandbox_ivr_retry_cap_ends_call():
    machine = SandboxIvrStateMachine(lang="en-US", outcome="confirmed", max_retries=1)
    machine.start()
    retry = machine.handle_dtmf("9")
    assert retry.stage == SandboxIvrStage.STAGE_1_MENU
    assert retry.ended is False

    ended = machine.handle_dtmf("9")
    assert ended.stage == SandboxIvrStage.ENDED
    assert ended.ended is True


def test_sandbox_ivr_invalid_outcome_and_early_pickup_rejected():
    with pytest.raises(ValueError):
        SandboxIvrStateMachine(outcome="unknown")  # type: ignore[arg-type]

    machine = SandboxIvrStateMachine()
    machine.start()
    with pytest.raises(RuntimeError):
        machine.advance_hold_to_human()


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["en-US", "ko-KR", "ja-JP"])
@pytest.mark.parametrize("outcome", ["confirmed", "denied", "uncertain"])
async def test_sandbox_ivr_bridge_dtmf_and_data_packets(lang: str, outcome: str):
    import json
    from voice_inquiry_mcp.adapters.sandbox_ivr_agent import SandboxIvrLiveKitBridge

    published: list[dict] = []

    class FakeParticipant:
        async def publish_data(self, raw: bytes, reliable: bool = True) -> None:
            published.append(json.loads(raw.decode("utf-8")))

    class FakeRoom:
        def __init__(self) -> None:
            self.local_participant = FakeParticipant()
            self.handlers = {}

        def on(self, event: str, fn) -> None:
            self.handlers[event] = fn

    machine = SandboxIvrStateMachine(lang=lang, outcome=outcome)  # type: ignore[arg-type]
    room = FakeRoom()
    bridge = SandboxIvrLiveKitBridge(machine=machine, room=room, hold_delay_sec=0.0)
    bridge.attach_room_listeners()
    assert "dtmf_received" in room.handlers
    assert "data_received" in room.handlers

    opening = await bridge.start()
    assert opening.stage == SandboxIvrStage.STAGE_1_MENU

    stage2 = await bridge.handle_dtmf("1")
    assert stage2.stage == SandboxIvrStage.STAGE_2_MENU

    human = await bridge.handle_dtmf("2", auto_advance_hold=True)
    assert human.stage == SandboxIvrStage.HUMAN_GREETING

    ans = await bridge.handle_data_packet(
        json.dumps({"type": "caller_speech", "text": "Do you have it in stock?"})
    )
    assert ans["ok"] is True
    assert ans["stage"] == SandboxIvrStage.ANSWERED.value
    assert len(published) >= 5


@pytest.mark.asyncio
async def test_sandbox_ivr_entrypoint_handles_malformed_metadata():
    from voice_inquiry_mcp.adapters import sandbox_ivr_agent

    published: list[dict] = []

    class FakeParticipant:
        async def publish_data(self, raw: bytes, reliable: bool = True) -> None:
            import json
            published.append(json.loads(raw.decode("utf-8")))

    class FakeJob:
        metadata = "{malformed-json"

    class FakeRoom:
        local_participant = FakeParticipant()

        def on(self, _event: str, _fn) -> None:
            return None

    class FakeCtx:
        job = FakeJob()
        room = FakeRoom()

        async def connect(self) -> None:
            return None

    await sandbox_ivr_agent.entrypoint(FakeCtx())
    assert len(published) == 1
    assert published[0]["stage"] == SandboxIvrStage.STAGE_1_MENU.value
