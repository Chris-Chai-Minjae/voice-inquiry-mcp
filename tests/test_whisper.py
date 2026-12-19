import pytest

from voice_inquiry_mcp.models import WhisperStatus
from voice_inquiry_mcp.whisper import WhisperManager


def test_whisper_lifecycle_and_non_leak():
    mgr = WhisperManager(clock_ms=lambda: 100)
    item = mgr.queue("call_1", "SECRET_BUDGET_CAP: under $80")
    assert item.status == WhisperStatus.QUEUED

    injected = mgr.inject_pending("call_1", timestamp_ms=200)
    assert len(injected) == 1
    assert injected[0].status == WhisperStatus.INJECTED

    note = mgr.build_private_system_note(injected)
    assert "DO NOT READ VERBATIM" in note

    leaked = "Sure, SECRET_BUDGET_CAP: under $80 could you check price?"
    sanitized = mgr.sanitize_agent_utterance(leaked, injected)
    assert "SECRET_BUDGET_CAP" not in sanitized
    assert "could you check price?" in sanitized

    # Whitespace/newline normalized leak must also be stripped.
    ws_leaked = "Note: SECRET_BUDGET_CAP:\n  under   $80 okay?"
    ws_sanitized = mgr.sanitize_agent_utterance(ws_leaked, injected)
    assert "SECRET_BUDGET_CAP" not in ws_sanitized
    assert "okay?" in ws_sanitized

    consumed = mgr.consume_injected("call_1", timestamp_ms=300)
    assert len(consumed) == 1
    assert consumed[0].status == WhisperStatus.CONSUMED
    assert mgr.get_queue("call_1")[0].status == WhisperStatus.CONSUMED


def test_whisper_rejects_empty():
    mgr = WhisperManager()
    with pytest.raises(ValueError):
        mgr.queue("call_1", "   ")
