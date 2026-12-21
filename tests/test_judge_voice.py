import asyncio
import inspect

import pytest

from voice_inquiry_mcp import judge_voice
from voice_inquiry_mcp.judge_line import JUDGE_LEDGER_SALT_DEFAULT, JudgeLineConfig
from voice_inquiry_mcp.judge_voice import (
    CodeSpeechWhitelist,
    _ledger_salt_is_valid,
    _redact_for_log,
    _run_realtime_judge,
    await_transcript_sync,
    gated_transcription_node,
    gated_tts_node,
    speech_handle_failed,
)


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


@pytest.mark.asyncio
async def test_await_transcript_sync_waits_for_committed_turns():
    pending = {"count": 2}
    pending_event = asyncio.Event()
    transcript_event = asyncio.Event()
    has_transcript = {"value": False}

    async def finish_transcription():
        await asyncio.sleep(0.02)
        pending["count"] = 1
        pending_event.clear()
        await asyncio.sleep(0.02)
        pending["count"] = 0
        has_transcript["value"] = True
        pending_event.set()
        transcript_event.set()

    waiter = asyncio.create_task(
        await_transcript_sync(
            pending=lambda: pending["count"],
            pending_event=pending_event,
            transcript_event=transcript_event,
            has_transcript=lambda: has_transcript["value"],
            timeout=1.5,
        )
    )
    await finish_transcription()
    assert await waiter is True


@pytest.mark.asyncio
async def test_await_transcript_sync_fails_closed_on_timeout():
    pending_event = asyncio.Event()
    transcript_event = asyncio.Event()
    ok = await await_transcript_sync(
        pending=lambda: 1,
        pending_event=pending_event,
        transcript_event=transcript_event,
        has_transcript=lambda: True,
        timeout=0.05,
    )
    assert ok is False

    transcript_event.clear()
    ok_empty = await await_transcript_sync(
        pending=lambda: 0,
        pending_event=pending_event,
        transcript_event=transcript_event,
        has_transcript=lambda: False,
        timeout=0.05,
    )
    assert ok_empty is False


def test_realtime_judge_speaks_fixed_lines_from_code_and_drops_free_model_audio():
    src = inspect.getsource(judge_voice)
    assert "generate_reply" not in src
    assert "session.say(" in src
    assert "tts=tts" in src
    assert "def realtime_audio_output_node" in src
    assert "ToolResult(decision.to_json(), reply_required=False)" in src
    assert "ToolResult(json.dumps(result), reply_required=False)" in src
    assert '"summary_speech"' in src
    assert "_speak_silence_farewell_and_finish" in src
    assert "remaining_silence <= 0" in src
    assert "silence_timeout_sec" in src


def test_summary_playout_is_not_awaited_inside_the_tool_and_marks_after_playout():
    src = inspect.getsource(judge_voice)
    tool_start = src.index("async def record_stock_result(")
    tool_end = src.index("async def finish_call(", tool_start)
    tool_src = src[tool_start:tool_end]
    assert "wait_for_playout" not in tool_src
    assert "await_transcript_sync(" in tool_src
    assert "stale_transcript=stale" in tool_src
    assert "_spawn_task(" in tool_src
    finish_src = src[tool_end:src.index("def _on_user_transcribed", tool_end)]
    assert 'request_finish(reason or "completed", near_cap=near_cap)' in finish_src
    summary_start = src.index("async def _speak_summary_then_farewell")
    summary_end = src.index("async def _speak_silence_farewell_and_finish", summary_start)
    summary_src = src[summary_start:summary_end]
    assert summary_src.index("await _code_say(summary") < summary_src.index(
        "gate.mark_summary_spoken()"
    )
    assert "summary_verbatim=summary == decision.summary_text" in summary_src


def test_judge_voice_uses_code_tts_key_guard():
    src = inspect.getsource(judge_voice)
    assert "ELEVENLABS_API_KEY is required for code-spoken lines" in src
    assert "_set_audio_input_enabled(session, False)" in src


def test_realtime_judge_filters_model_tts_and_transcripts_to_code_lines():
    src = inspect.getsource(judge_voice)
    assert "def tts_node" in src
    assert "def transcription_node" in src
    assert "Agent.default.tts_node" in src
    assert "gated_tts_node" in src
    assert "gated_transcription_node" in src
    assert '"tts_text_dropped"' in src
    assert '"transcript_text_dropped"' in src


@pytest.mark.asyncio
async def test_gated_tts_node_drops_model_text_and_allows_registered_code_line():
    whitelist = CodeSpeechWhitelist()
    synthesized: list[str] = []
    dropped: list[str] = []

    async def fake_synthesize(chunks):
        text = ""
        async for chunk in chunks:
            text += chunk
        synthesized.append(text)
        yield b"audio-frame"

    async def model_text():
        yield "Great, "
        yield "you have them in stock!"

    frames = [
        frame
        async for frame in gated_tts_node(
            model_text(),
            synthesize=fake_synthesize,
            whitelist=whitelist,
            on_dropped=dropped.append,
        )
    ]
    assert frames == []
    assert synthesized == []
    assert dropped == ["Great, you have them in stock!"]

    line = (
        "Here is the result: Demo Store has Trail Shoes in stock "
        "and can hold one for two hours."
    )
    whitelist.register(line)

    async def code_text():
        yield line

    frames = [
        frame
        async for frame in gated_tts_node(
            code_text(),
            synthesize=fake_synthesize,
            whitelist=whitelist,
            on_dropped=dropped.append,
        )
    ]
    assert frames == [b"audio-frame"]
    assert synthesized == [line]
    assert len(dropped) == 1


@pytest.mark.asyncio
async def test_gated_transcription_node_drops_model_text_and_allows_code_line():
    whitelist = CodeSpeechWhitelist()
    dropped: list[str] = []

    async def model_text():
        yield "Demo Store has Trail Shoes in stock."

    out = [
        chunk
        async for chunk in gated_transcription_node(
            model_text(),
            whitelist=whitelist,
            on_dropped=dropped.append,
        )
    ]
    assert out == []
    assert dropped == ["Demo Store has Trail Shoes in stock."]

    line = "Thank you for your time. Goodbye!"
    whitelist.register(line)

    async def code_text():
        yield line

    out = [
        chunk
        async for chunk in gated_transcription_node(
            code_text(),
            whitelist=whitelist,
            on_dropped=dropped.append,
        )
    ]
    assert out == [line]
    assert len(dropped) == 1


class _FakeSpeechHandle:
    def __init__(self, *, interrupted=False, error=None):
        self.interrupted = interrupted
        self._error = error

    def exception(self):
        return self._error


def test_speech_handle_failure_detects_interruption_exception_and_tts_errors():
    assert (
        speech_handle_failed(
            _FakeSpeechHandle(),
            tts_errors_before=0,
            tts_error_total=0,
        )
        is False
    )
    assert (
        speech_handle_failed(
            _FakeSpeechHandle(interrupted=True),
            tts_errors_before=0,
            tts_error_total=0,
        )
        is True
    )
    assert (
        speech_handle_failed(
            _FakeSpeechHandle(error=RuntimeError("tts failed")),
            tts_errors_before=0,
            tts_error_total=0,
        )
        is True
    )
    assert (
        speech_handle_failed(
            _FakeSpeechHandle(),
            tts_errors_before=2,
            tts_error_total=3,
        )
        is True
    )


class _FakeCtx:
    def __init__(self):
        self.deleted = 0

    async def delete_room(self):
        self.deleted += 1


@pytest.mark.asyncio
async def test_missing_salt_or_tts_key_hangs_up_the_room(monkeypatch, tmp_path):
    ledger = tmp_path / "guard.json"
    monkeypatch.setenv("JUDGE_LINE_GUARD_LEDGER", str(ledger))
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.delenv("ELEVEN_API_KEY", raising=False)

    salt_ctx = _FakeCtx()
    await _run_realtime_judge(
        salt_ctx,
        JudgeLineConfig(live_mode=True, ledger_salt=""),
        "+15550101",
    )
    assert salt_ctx.deleted == 1

    key_ctx = _FakeCtx()
    await _run_realtime_judge(
        key_ctx,
        JudgeLineConfig(live_mode=True, ledger_salt="production-salt"),
        "+15550101",
    )
    assert key_ctx.deleted == 1


def test_summary_and_opening_failures_end_the_call_without_marking_summary_spoken():
    src = inspect.getsource(judge_voice)
    assert "opening_speech_failed" in src
    assert "if not opening_ok:" in src
    assert "summary_speech_failed" in src
    summary_start = src.index("async def _speak_summary_then_farewell")
    summary_end = src.index("async def _speak_silence_farewell_and_finish", summary_start)
    summary_src = src[summary_start:summary_end]
    assert summary_src.index("if not started:") < summary_src.index(
        "gate.mark_summary_spoken()"
    )
    assert "finish_event.set()" in summary_src.split("gate.mark_summary_spoken()")[0]
    assert '"code_speech_failed"' in src
    assert 'session.on("error", _on_session_error)' in src


def test_is_unrecoverable_tts_error_only_counts_unrecoverable():
    from voice_inquiry_mcp.judge_voice import is_unrecoverable_tts_error

    class _Err:
        def __init__(self, type_, recoverable):
            self.type = type_
            self.recoverable = recoverable

    assert is_unrecoverable_tts_error(_Err("tts_error", True)) is False
    assert is_unrecoverable_tts_error(_Err("tts_error", False)) is True
    assert is_unrecoverable_tts_error(_Err("stt_error", False)) is False
    src = inspect.getsource(judge_voice)
    assert "if is_unrecoverable_tts_error(error):" in src


def test_recoverable_tts_error_that_succeeds_on_retry_is_success():
    handle = _FakeSpeechHandle()
    # A recoverable error was retried and succeeded: the unrecoverable count did
    # not change and the handle finished without an exception.
    assert (
        speech_handle_failed(
            handle,
            tts_errors_before=0,
            tts_error_total=0,
        )
        is False
    )


def test_markdown_and_emoji_names_are_normalized_before_whitelist_match():
    from voice_inquiry_mcp.judge_line import build_judge_script
    from voice_inquiry_mcp.judge_realtime import fixed_opening_text
    from voice_inquiry_mcp.speech_text import normalize_tts_text

    cfg = JudgeLineConfig(
        item="**Trail Shoes** 👟",
        store_name="# Demo Store 🎉",
        hold_hours=2,
    )
    opening = fixed_opening_text(cfg)
    assert "**" not in opening
    assert "🎉" not in opening
    assert "👟" not in opening
    assert "# " not in opening
    assert "Trail Shoes" in opening
    assert "Demo Store" in opening
    script = build_judge_script(
        "en-US",
        item=cfg.item,
        store_name=cfg.store_name,
        hold_hours=2,
    )
    assert "**" not in script.summary_confirmed
    assert "🎉" not in script.summary_confirmed

    whitelist = CodeSpeechWhitelist()
    raw_line = "**Demo Store** has Trail Shoes in stock. 🎉"
    whitelist.register(raw_line)
    livekit_filtered = normalize_tts_text(raw_line)
    assert livekit_filtered == "Demo Store has Trail Shoes in stock. "
    assert whitelist.allows(livekit_filtered) is True


def test_judge_voice_logs_classifier_veto_and_hold_unparsed_components():
    src = inspect.getsource(judge_voice)
    assert "classifier.classify(" in src
    assert '"classifier_result"' in src
    assert '"classifier_error"' in src
    assert '"gate_decision"' in src
    assert "classifier_status=decision.classifier_status.value" in src
    assert "classifier_hold=decision.classifier_hold.value" in src
    assert "veto_reason=decision.veto_reason" in src
    assert "evidence_ok=decision.evidence_ok" in src
    assert "classifier_latency_ms" in src
    assert '"hold_unparsed"' in src
    assert "hold_unparsed=decision.hold_unparsed" in src
