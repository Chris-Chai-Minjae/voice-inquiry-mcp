from voice_inquiry_mcp.hold_detector import HoldDetector
from voice_inquiry_mcp.models import HoldState


def test_hold_music_suppresses_and_human_greeting_resumes():
    detector = HoldDetector()
    assert detector.state == HoldState.ACTIVE
    assert not detector.should_suppress_speech

    t1 = detector.observe("Please hold while we connect you.", timestamp_ms=1000)
    assert t1.state == HoldState.ON_HOLD
    assert t1.suppress_speech is True
    assert detector.should_suppress_speech is True

    t2 = detector.observe("[hold music]", is_music=True, timestamp_ms=2000)
    assert t2.state == HoldState.ON_HOLD
    assert t2.suppress_speech is True

    t3 = detector.observe("Hello, how can I help you?", timestamp_ms=5000)
    assert t3.state == HoldState.RESUMED
    assert t3.suppress_speech is False
    assert t3.resumed_now is True
    assert detector.events[-1]["hold_duration_ms"] == 4000


def test_ko_and_ja_hold_and_pickup():
    ko = HoldDetector()
    assert ko.observe("잠시만 기다려 주세요.", timestamp_ms=100).suppress_speech is True
    assert ko.observe("여보세요?", timestamp_ms=900).resumed_now is True

    ja = HoldDetector()
    assert ja.observe("そのままお待ちください。", timestamp_ms=100).suppress_speech is True
    assert ja.observe("もしもし、お待たせいたしました。", timestamp_ms=1200).resumed_now is True

    ja_short = HoldDetector()
    assert ja_short.observe("そのままお待ちください。", timestamp_ms=100).suppress_speech is True
    assert ja_short.observe("はい お待たせしました", timestamp_ms=900).resumed_now is True


def test_automated_system_prompt_does_not_resume_hold():
    detector = HoldDetector()
    assert detector.observe("Please hold.", timestamp_ms=100).suppress_speech is True
    t = detector.observe("This is an automated system.", timestamp_ms=500)
    assert t.state == HoldState.ON_HOLD
    assert t.suppress_speech is True
    assert t.resumed_now is False
