import pytest

from voice_inquiry_mcp.etiquette import EtiquetteGate, load_etiquette_policy
from voice_inquiry_mcp.models import EtiquetteState


def test_verified_and_experimental_policy_packs():
    for lang in ("en-US", "ko-KR", "ja-JP"):
        policy = load_etiquette_policy(lang)
        assert policy.status == "verified"
    exp = load_etiquette_policy("fr-FR")
    assert exp.status == "experimental"
    assert exp.required_farewell_phrases


def test_early_thank_you_rejected_when_last_turn_not_farewell():
    gate = EtiquetteGate(lang="en-US")
    gate.record_agent_turn("Thank you for checking.", playback_completed=True)
    assert gate.state == EtiquetteState.READY_TO_HANGUP

    # Subsequent non-farewell turn MUST invalidate hangup permission.
    gate.record_agent_turn("Wait, do you also carry blue?", playback_completed=True)
    decision = gate.can_end_call()
    assert not decision.allowed
    assert decision.state == EtiquetteState.IDLE
    assert gate.verified is False


def test_playback_pending_blocks_hangup_until_completed():
    gate = EtiquetteGate(lang="ko-KR", post_farewell_wait_sec=1.5)
    gate.record_agent_turn("확인해 주셔서 감사합니다.", playback_completed=False)
    blocked = gate.can_end_call()
    assert not blocked.allowed
    assert blocked.state == EtiquetteState.FAREWELL_PENDING

    gate.mark_playback_completed()
    allowed = gate.can_end_call()
    assert allowed.allowed
    assert allowed.state == EtiquetteState.READY_TO_HANGUP
    assert allowed.wait_sec == pytest.approx(1.5)
    assert gate.verified is True


@pytest.mark.parametrize(
    ("lang", "farewell"),
    [
        ("ko-KR", "감사합니다. 수고하세요."),
        ("ja-JP", "ご確認ありがとうございます。失礼いたします。"),
        ("en-US", "Thank you for your time. Goodbye!"),
    ],
)
def test_multilingual_farewell_phrases_pass(lang: str, farewell: str):
    gate = EtiquetteGate(lang=lang)
    decision = gate.can_end_call(last_agent_turn=farewell, playback_completed=True)
    assert decision.allowed
    assert decision.state == EtiquetteState.READY_TO_HANGUP
    assert decision.wait_sec == pytest.approx(1.0)


def test_remote_hangup_bypasses_wait():
    gate = EtiquetteGate(lang="ja-JP")
    decision = gate.can_end_call(
        last_agent_turn="もしもし",
        playback_completed=False,
        remote_hangup=True,
    )
    assert decision.allowed
    assert decision.bypassed_by_remote_hangup is True
    assert decision.wait_sec == 0.0

    # Explicit remote_hangup=False must NOT remain sticky from an earlier bypass.
    rechecked = gate.can_end_call(
        last_agent_turn="もしもし",
        playback_completed=False,
        remote_hangup=False,
    )
    assert not rechecked.allowed


def test_negated_farewell_is_rejected():
    gate = EtiquetteGate(lang="en-US")
    decision = gate.can_end_call(
        last_agent_turn="Don't say thank you, I'm hanging up.",
        playback_completed=True,
    )
    assert not decision.allowed
    assert decision.state == EtiquetteState.IDLE
