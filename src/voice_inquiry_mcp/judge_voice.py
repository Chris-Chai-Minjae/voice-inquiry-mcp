"""LiveKit Cloud voice runtime for the judge line, mock store IVR, and PSTN loopback."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import time
from datetime import timedelta
from typing import Any, Callable

from voice_inquiry_mcp.adapters.sandbox_ivr_agent import (
    SandboxIvrStage,
    SandboxIvrStateMachine,
    get_sandbox_script,
)
from voice_inquiry_mcp.adapters.livekit_agent import dtmf_code_for_digit
from voice_inquiry_mcp.classifier import StockAnswerClassifier
from voice_inquiry_mcp.etiquette import EtiquetteGate
from voice_inquiry_mcp.extractor import transcript_language
from voice_inquiry_mcp.judge_line import (
    JUDGE_LEDGER_SALT_DEFAULT,
    JudgeLineConfig,
    JudgeLineGuard,
    LoopbackInquiryFlow,
    LoopbackStage,
    build_judge_script,
    caller_from_sip_attributes,
    route_inbound_call,
)
from voice_inquiry_mcp.judge_realtime import (
    RealtimeJudgeGate,
    RealtimeVoiceSettings,
    fixed_opening_text,
    realtime_instructions,
)
from voice_inquiry_mcp.models import SafetyCheckResult, TranscriptTurn
from voice_inquiry_mcp.redaction import redact_numbers
from voice_inquiry_mcp.safety import PreDialGuard
from voice_inquiry_mcp.speech_text import normalize_tts_text

logger = logging.getLogger("voice-inquiry-mcp.judge-voice")


def _parse_duration(value: Any, default: float, minimum: float = 0.0, maximum: float = 600.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed < minimum:
        parsed = default
    return min(maximum, parsed)


def parse_job_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def check_loopback_target(config: JudgeLineConfig, target_number: str) -> SafetyCheckResult:
    guard = PreDialGuard(
        allowlist=[config.judge_number] if config.judge_number else [],
        max_duration_sec=config.max_call_seconds,
    )
    return guard.check(
        target_number,
        dry_run=not config.live_mode,
        consume_quota=config.live_mode,
    )


class LiveVoiceCall:
    """Small wrapper around `AgentSession` for STT transcription and TTS playback."""

    def __init__(
        self,
        ctx: Any,
        config: JudgeLineConfig,
        *,
        tts_only: bool = False,
    ) -> None:
        self.ctx = ctx
        self.config = config
        self.tts_only = tts_only
        self.session: Any = None
        self.events: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.closed = asyncio.Event()
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        from livekit.agents import Agent, AgentSession
        from livekit.plugins import elevenlabs, silero

        api_key = os.getenv("ELEVENLABS_API_KEY", "").strip() or os.getenv(
            "ELEVEN_API_KEY", ""
        ).strip()
        if not api_key:
            raise RuntimeError(
                "ELEVENLABS_API_KEY is required for live judge-line voice calls."
            )
        tts = elevenlabs.TTS(api_key=api_key, voice_id=self.config.tts_voice_id)
        if self.tts_only:
            self.session = AgentSession(tts=tts, vad=None)
        else:
            vad = silero.VAD.load()
            stt = elevenlabs.STT(api_key=api_key, model=self.config.stt_model)
            self.session = AgentSession(
                stt=stt,
                tts=tts,
                vad=vad,
                turn_handling={
                    "turn_detection": "vad",
                    "endpointing": {"min_delay": 0.8, "max_delay": 2.5},
                    "interruption": {"enabled": False},
                },
            )
        self.session.on("user_input_transcribed", self._on_transcript)
        self.session.on("close", self._on_close)
        room = self.ctx.room
        if hasattr(room, "on"):
            room.on("disconnected", self._on_room_disconnected)
            room.on("sip_dtmf_received", self._on_dtmf)
        agent = Agent(instructions="You are an AI phone assistant for voice-inquiry-mcp.")
        await self.session.start(agent=agent, room=room)
        self._started = True

    def _on_transcript(self, event: Any) -> None:
        if not bool(getattr(event, "is_final", True)):
            return
        text = str(getattr(event, "transcript", "") or "").strip()
        if text:
            self.events.put_nowait(("transcript", text))

    def _on_dtmf(self, event: Any) -> None:
        digit = str(getattr(event, "digit", "") or "").strip()
        if not digit:
            code = getattr(event, "code", None)
            digit = str(code) if code is not None else ""
        if digit:
            self.events.put_nowait(("dtmf", digit))

    def _on_close(self, *_args: Any) -> None:
        self.closed.set()

    def _on_room_disconnected(self, *_args: Any) -> None:
        self.closed.set()

    async def wait_event(self, timeout: float) -> tuple[str, str] | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while True:
            if self.closed.is_set():
                return None
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                return await asyncio.wait_for(self.events.get(), timeout=min(remaining, 0.5))
            except TimeoutError:
                continue

    async def say(self, text: str) -> None:
        if not text or self.session is None:
            return
        handle = self.session.say(text, allow_interruptions=False)
        await handle.wait_for_playout()

    async def publish_dtmf(self, digit: str) -> None:
        code = dtmf_code_for_digit(digit)
        await self.ctx.room.local_participant.publish_dtmf(code=code, digit=digit)

    async def close(self) -> None:
        if self.session is not None:
            try:
                await asyncio.wait_for(self.session.aclose(), timeout=5.0)
            except Exception:
                logger.warning("failed to close voice session", exc_info=True)
        self.closed.set()

    async def delete_room(self, room_name: str | None = None) -> None:
        try:
            await asyncio.wait_for(self.ctx.delete_room(room_name), timeout=5.0)
        except Exception:
            logger.warning("failed to delete room", exc_info=True)


async def _wait_for_sip_caller(ctx: Any, timeout: float = 8.0) -> tuple[str, Any]:
    from livekit import rtc

    participant = await asyncio.wait_for(
        ctx.wait_for_participant(kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP),
        timeout=timeout,
    )
    caller = caller_from_sip_attributes(getattr(participant, "attributes", {}))
    return caller, participant


async def _run_loopback_inquiry(
    ctx: Any,
    config: JudgeLineConfig,
    meta: dict[str, Any],
) -> None:
    from livekit import api

    transport = str(meta.get("transport") or meta.get("callee") or "").strip().lower()
    webrtc_loopback = transport in ("webrtc", "test_room", "mock_store")
    if webrtc_loopback:
        target_number = str(meta.get("target_number") or "webrtc-mock-store").strip()
    else:
        target_number = str(
            meta.get("target_number")
            or meta.get("judge_number")
            or config.judge_number
            or ""
        ).strip()
        if not target_number or not config.sip_outbound_trunk_id:
            logger.error("loopback metadata/trunk missing; cannot place PSTN call")
            return
    flow = LoopbackInquiryFlow(config=config, target_number=target_number)
    flow.start()
    if webrtc_loopback:
        logger.info(
            "loopback WebRTC test-room mode; skipping SIP dial",
            extra={"judge_event": "loopback_webrtc"},
        )
    else:
        pre_dial = check_loopback_target(config, target_number)
        if not pre_dial.allowed:
            flow.record_sip_failure(403, "pre-dial guard denied loopback target")
            logger.warning(
                "loopback pre-dial blocked",
                extra={"rule": pre_dial.rule_triggered or "unknown"},
            )
            return
    voice = LiveVoiceCall(ctx, config)
    await voice.start()
    loopback_classifier = StockAnswerClassifier(
        model=config.classifier_model,
        timeout=config.classifier_timeout_sec,
    )
    warmup_task: asyncio.Task[Any] | None = asyncio.create_task(
        loopback_classifier.warmup(item=config.item, language=flow.lang),
        name="loopback_classifier_warmup",
    )

    async def _cancel_warmup() -> None:
        nonlocal warmup_task
        if warmup_task is not None and not warmup_task.done():
            warmup_task.cancel()
            await asyncio.gather(warmup_task, return_exceptions=True)
        warmup_task = None

    if not webrtc_loopback:
        try:
            await ctx.api.sip.create_sip_participant(
                api.CreateSIPParticipantRequest(
                    sip_trunk_id=config.sip_outbound_trunk_id,
                    sip_call_to=target_number,
                    room_name=ctx.room.name,
                    participant_identity="inquiry-sip-callee",
                    participant_name=config.store_name,
                    wait_until_answered=True,
                    max_call_duration=timedelta(seconds=config.max_call_seconds),
                    ringing_timeout=timedelta(seconds=30),
                )
            )
        except api.SipCallError as exc:
            code = getattr(exc, "sip_status_code", None) or getattr(exc, "sip_status", None) or 480
            update = flow.record_sip_failure(int(code), str(exc))
            logger.warning("outbound SIP leg failed", extra={"sip_status": code})
            await _cancel_warmup()
            await voice.close()
            await loopback_classifier.aclose()
            await voice.delete_room()
            return
        except Exception:
            logger.exception("outbound SIP call failed")
            flow.record_sip_failure(480, "outbound SIP call failed")
            await _cancel_warmup()
            await voice.close()
            await loopback_classifier.aclose()
            await voice.delete_room()
            return

    try:
        while flow.remaining_seconds() > 0:
            event = await voice.wait_event(min(flow.remaining_seconds(), 1.0))
            if event is None:
                if voice.closed.is_set():
                    break
                continue
            kind, text = event
            if kind != "transcript":
                continue
            verdict = None
            if flow.stage == LoopbackStage.AWAIT_ANSWER:
                if warmup_task is not None:
                    try:
                        await warmup_task
                    except Exception:
                        pass
                    warmup_task = None
                verdict = await loopback_classifier.classify(
                    [
                        TranscriptTurn(
                            speaker="callee", text=text.strip(), lang=flow.lang
                        )
                    ],
                    item=config.item,
                    language=flow.lang,
                )
            update = flow.observe_callee_text(text, classifier_output=verdict)
            if update.dtmf_digit:
                await voice.publish_dtmf(update.dtmf_digit)
            if update.suppress_speech or update.prompt is None:
                continue
            if update.stage.value == "ended":
                break
            await voice.say(update.prompt.text)
            if update.prompt.kind == "summary":
                farewell = flow.on_summary_playback_completed()
                await voice.say(farewell.text)
                decision = flow.on_farewell_playback_completed()
                await asyncio.sleep(decision.wait_sec)
                break
        await _cancel_warmup()
        await voice.close()
        await loopback_classifier.aclose()
        await voice.delete_room()
    except asyncio.CancelledError:
        await _cancel_warmup()
        await voice.close()
        await loopback_classifier.aclose()
        raise


def _log_judge_event(judge_event: str, caller_hash: str, **fields: Any) -> None:
    payload: dict[str, Any] = {
        "judge_event": judge_event,
        "caller_hash": caller_hash,
    }
    payload.update(fields)
    logger.info("judge call event", extra=payload)


def _set_audio_input_enabled(session: Any, enabled: bool) -> None:
    input_ctrl = getattr(session, "input", None)
    set_fn = getattr(input_ctrl, "set_audio_enabled", None)
    if callable(set_fn):
        set_fn(enabled)


def _redact_for_log(value: Any) -> str:
    return redact_numbers(value, max_chars=1200)


def _ledger_salt_is_valid(salt: str | None) -> bool:
    clean = (salt or "").strip()
    return bool(clean) and clean != JUDGE_LEDGER_SALT_DEFAULT


async def await_transcript_sync(
    *,
    pending: Callable[[], int],
    pending_event: asyncio.Event,
    transcript_event: asyncio.Event,
    has_transcript: Callable[[], bool],
    timeout: float = 2.5,
) -> bool:
    """Wait until every committed user turn is transcribed; False means fail closed."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while pending() > 0:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False
        try:
            await asyncio.wait_for(pending_event.wait(), timeout=remaining)
        except (TimeoutError, asyncio.TimeoutError):
            return False
    if not has_transcript():
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False
        try:
            await asyncio.wait_for(transcript_event.wait(), timeout=remaining)
        except (TimeoutError, asyncio.TimeoutError):
            return False
    return True


def _extract_item_text(item: Any) -> tuple[str, str]:
    role = str(getattr(item, "role", "") or "")
    text_content = getattr(item, "text_content", None)
    if isinstance(text_content, str) and text_content.strip():
        return role, text_content.strip()
    content = getattr(item, "content", None)
    if isinstance(content, str):
        return role, content.strip()
    if isinstance(content, list):
        parts = [part for part in content if isinstance(part, str) and part.strip()]
        return role, " ".join(parts).strip()
    return role, ""


def prewarm_judge_worker(proc: Any) -> None:
    """Preload the realtime model classes so the opening starts immediately."""
    try:
        from livekit.agents.inference.realtime import RealtimeModel  # noqa: F401
        from openai.types.realtime.audio_transcription import AudioTranscription  # noqa: F401
        from openai.types.realtime.realtime_audio_input_turn_detection import (  # noqa: F401
            ServerVad,
        )
        from openai.types.realtime.realtime_reasoning import RealtimeReasoning  # noqa: F401
    except Exception:
        return
    userdata = getattr(proc, "userdata", None)
    if isinstance(userdata, dict):
        userdata["judge_realtime_prewarmed"] = True


def _normalize_speech_text(text: Any) -> str:
    return " ".join(normalize_tts_text(str(text or "")).split())


class CodeSpeechWhitelist:
    """Exact-line whitelist for TTS and transcript text produced by code."""

    def __init__(self) -> None:
        self._lines: set[str] = set()

    def register(self, text: str) -> str:
        normalized = _normalize_speech_text(text)
        if normalized:
            self._lines.add(normalized)
        return normalized

    def allows(self, text: str) -> bool:
        normalized = _normalize_speech_text(text)
        return bool(normalized) and normalized in self._lines


async def _collect_text_stream(text: Any) -> str:
    if isinstance(text, str):
        return text
    parts: list[str] = []
    async for chunk in text:
        parts.append(str(chunk))
    return "".join(parts)


async def gated_tts_node(
    text: Any,
    *,
    synthesize: Callable[[Any], Any],
    whitelist: CodeSpeechWhitelist,
    on_dropped: Callable[[str], None],
) -> Any:
    full_text = await _collect_text_stream(text)
    if not whitelist.allows(full_text):
        on_dropped(full_text)
        return

    async def _single_chunk() -> Any:
        yield full_text

    result = synthesize(_single_chunk())
    if inspect.isawaitable(result):
        result = await result
    if result is None:
        return
    async for frame in result:
        yield frame


async def gated_transcription_node(
    text: Any,
    *,
    whitelist: CodeSpeechWhitelist,
    on_dropped: Callable[[str], None],
) -> Any:
    full_text = await _collect_text_stream(text)
    if not whitelist.allows(full_text):
        on_dropped(full_text)
        return
    yield full_text


async def _hangup_room(ctx: Any) -> None:
    delete_room = getattr(ctx, "delete_room", None)
    if not callable(delete_room):
        return
    try:
        await asyncio.wait_for(delete_room(), timeout=5.0)
    except Exception:
        logger.warning("failed to hang up room", exc_info=True)


def is_unrecoverable_tts_error(error: Any) -> bool:
    """A recoverable TTS error is retried by LiveKit and does not fail the line."""

    if str(getattr(error, "type", "") or "") != "tts_error":
        return False
    return not bool(getattr(error, "recoverable", False))


def speech_handle_failed(
    handle: Any,
    *,
    tts_errors_before: int,
    tts_error_total: int,
) -> bool:
    if bool(getattr(handle, "interrupted", False)):
        return True
    exception_fn = getattr(handle, "exception", None)
    if callable(exception_fn):
        try:
            if exception_fn() is not None:
                return True
        except Exception:
            pass
    return tts_error_total > tts_errors_before


async def _run_judge_mode(
    ctx: Any,
    config: JudgeLineConfig,
    caller_number: str,
) -> None:
    await _run_realtime_judge(ctx, config, caller_number)


async def _run_realtime_judge(
    ctx: Any,
    config: JudgeLineConfig,
    caller_number: str,
) -> None:
    if not _ledger_salt_is_valid(config.ledger_salt):
        logger.error(
            "refusing to start judge line: JUDGE_LINE_LEDGER_SALT is unset or the public default"
        )
        _log_judge_event(
            "guard_denied",
            "",
            reason="ledger_salt_missing_or_default",
        )
        await _hangup_room(ctx)
        return
    settings = RealtimeVoiceSettings.from_env()
    guard = JudgeLineGuard(
        config,
        ledger_path=os.getenv(
            "JUDGE_LINE_GUARD_LEDGER", "/tmp/voice-inquiry-judge-guard.json"
        ),
        ledger_salt=config.ledger_salt,
    )
    guard.initialize_ledger()
    caller_hash = guard.caller_hash(caller_number)
    _log_judge_event(
        "call_start",
        caller_hash,
        live_mode=config.live_mode,
        max_call_seconds=config.max_call_seconds,
        model=settings.model,
        voice=settings.voice,
        speed=settings.speed,
        vad_threshold=settings.vad_threshold,
        prefix_padding_ms=settings.prefix_padding_ms,
        silence_duration_ms=settings.silence_duration_ms,
        transcription_model=settings.transcription_model,
        transcription_language=settings.transcription_language or "auto",
        barge_in=settings.barge_in,
        prewarm=settings.prewarm,
    )
    elevenlabs_key = os.getenv("ELEVENLABS_API_KEY", "").strip() or os.getenv(
        "ELEVEN_API_KEY", ""
    ).strip()
    if not elevenlabs_key:
        logger.error(
            "refusing to start judge line: ELEVENLABS_API_KEY is required for code-spoken lines"
        )
        _log_judge_event("guard_denied", caller_hash, reason="missing_tts_key")
        await _hangup_room(ctx)
        return

    guard_decision = guard.authorize_inbound(caller_number)
    if not guard_decision.allowed:
        _log_judge_event(
            "guard_denied",
            caller_hash,
            reason=guard_decision.reason,
        )
        blocked_text = build_judge_script(
            "en-US",
            item=config.item,
            store_name=config.store_name,
            hold_hours=config.hold_hours,
        ).blocked
        voice = LiveVoiceCall(ctx, config, tts_only=True)
        await voice.start()
        try:
            await voice.say(blocked_text)
            await asyncio.sleep(1.0)
        finally:
            await voice.close()
            await voice.delete_room()
        _log_judge_event(
            "final_result",
            caller_hash,
            final_status="blocked",
            summary_text=blocked_text,
            summary_spoken=True,
            end_reason="guard_denied",
            stage="ended",
            tool_calls=0,
        )
        return

    from livekit.agents import Agent, AgentSession, ToolResult, function_tool
    from livekit.agents.inference.realtime import RealtimeModel
    from livekit.plugins import elevenlabs
    from openai.types.realtime.audio_transcription import AudioTranscription
    from openai.types.realtime.realtime_audio_input_turn_detection import ServerVad
    from openai.types.realtime.realtime_reasoning import RealtimeReasoning

    loop = asyncio.get_running_loop()
    call_started_at = loop.time()
    call_deadline = call_started_at + float(config.max_call_seconds)
    tts = elevenlabs.TTS(api_key=elevenlabs_key, voice_id=config.tts_voice_id)

    gate = RealtimeJudgeGate(config, caller_lang="en-US")
    classifier = StockAnswerClassifier(
        model=config.classifier_model,
        timeout=config.classifier_timeout_sec,
    )
    warmup_task: asyncio.Task[Any] | None = None
    finish_event = asyncio.Event()
    closed_event = asyncio.Event()
    transcript_event = asyncio.Event()
    final_logged = asyncio.Event()
    session_ref: dict[str, Any] = {"session": None}
    code_end_task_ref: dict[str, Any] = {"task": None}
    activity = {"last": call_started_at, "active_speech": 0}
    background_tasks: set[asyncio.Task[Any]] = set()
    recorded_item_ids: set[str] = set()
    resolved_item_ids: set[str] = set()
    committed_speech_turns = 0
    resolved_transcript_turns = 0
    transcript_pending_event = asyncio.Event()
    transcript_pending_event.set()
    last_recorded_text = {"text": "", "at": 0.0}
    assistant_texts: list[str] = []
    code_speech = CodeSpeechWhitelist()
    tts_error_count = {"count": 0}

    def _on_tts_dropped(text: str) -> None:
        normalized = _normalize_speech_text(text)
        _log_judge_event(
            "tts_text_dropped",
            caller_hash,
            reason="not_whitelisted",
            text=_redact_for_log(normalized),
            text_chars=len(normalized),
        )
        logger.warning(
            "dropped non-whitelisted TTS text",
            extra={"judge_event": "tts_text_dropped", "text_chars": len(normalized)},
        )

    def _on_transcript_dropped(text: str) -> None:
        normalized = _normalize_speech_text(text)
        _log_judge_event(
            "transcript_text_dropped",
            caller_hash,
            reason="not_whitelisted",
            text=_redact_for_log(normalized),
            text_chars=len(normalized),
        )

    def _on_session_error(ev: Any) -> None:
        error = getattr(ev, "error", None)
        if str(getattr(error, "type", "") or "") != "tts_error":
            return
        recoverable = bool(getattr(error, "recoverable", False))
        if is_unrecoverable_tts_error(error):
            tts_error_count["count"] += 1
        _log_judge_event(
            "tts_error",
            caller_hash,
            error_label=str(getattr(error, "label", "") or ""),
            recoverable=recoverable,
        )

    def _normalize_phrase(text: str) -> str:
        return _normalize_speech_text(text)

    def _touch_activity() -> None:
        activity["last"] = loop.time()

    def _pending_turns() -> int:
        return max(0, committed_speech_turns - resolved_transcript_turns)

    def _refresh_pending_event() -> None:
        if _pending_turns() > 0:
            transcript_pending_event.clear()
        else:
            transcript_pending_event.set()
            transcript_event.set()

    def _note_speech_committed() -> None:
        nonlocal committed_speech_turns
        committed_speech_turns += 1
        _refresh_pending_event()

    def _resolve_transcript_turn(item_id: str | None) -> None:
        nonlocal resolved_transcript_turns
        if item_id:
            if item_id in resolved_item_ids:
                return
            resolved_item_ids.add(item_id)
        resolved_transcript_turns += 1
        _refresh_pending_event()

    def _spawn_task(coro: Any, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)
        return task

    def _current_script() -> Any:
        lang = transcript_language(gate.transcript, default=gate.caller_lang)
        return build_judge_script(
            lang,
            item=config.item,
            store_name=config.store_name,
            hold_hours=config.hold_hours,
        )

    def _log_final_once(
        end_reason: str,
        *,
        final_status: str | None = None,
        summary_text: str | None = None,
    ) -> None:
        if final_logged.is_set():
            return
        payload = gate.final_payload()
        if final_status is None:
            final_status = str(payload.get("final_status") or "no_result")
        if summary_text is None:
            summary_text = payload.get("summary_text")
        gate.end_reason = end_reason
        _log_judge_event(
            "final_result",
            caller_hash,
            final_status=final_status,
            summary_text=summary_text,
            summary_spoken=gate.summary_spoken,
            end_reason=end_reason,
            stage="ended",
            tool_calls=len(gate.tool_results),
            reask_count=gate.reask_count,
        )
        final_logged.set()

    def _record_user_text(
        text: str,
        language: str | None = None,
        *,
        item_id: str | None = None,
    ) -> bool:
        clean = (text or "").strip()
        if item_id and item_id in recorded_item_ids:
            return False
        now = loop.time()
        if (
            not item_id
            and clean
            and clean == last_recorded_text["text"]
            and now - last_recorded_text["at"] < 0.5
        ):
            return False
        if item_id:
            recorded_item_ids.add(item_id)
        if not clean:
            return False
        last_recorded_text["text"] = clean
        last_recorded_text["at"] = now
        gate.record_callee_turn(clean, language=language or gate.caller_lang)
        _log_judge_event(
            "callee_turn",
            caller_hash,
            stage="realtime_listening",
            turn=len(gate.transcript),
            language=gate.transcript[-1].lang,
            text_chars=len(clean),
            text=_redact_for_log(clean),
        )
        transcript_event.set()
        _touch_activity()
        return True

    def _speech_failed(handle: Any, tts_errors_before: int) -> bool:
        return speech_handle_failed(
            handle,
            tts_errors_before=tts_errors_before,
            tts_error_total=tts_error_count["count"],
        )

    async def _wait_playout(
        handle: Any,
        *,
        tts_errors_before: int = 0,
        timeout: float = 15.0,
    ) -> bool:
        if handle is None:
            return False
        wait_fn = getattr(handle, "wait_for_playout", None)
        if callable(wait_fn):
            try:
                maybe = wait_fn()
                if inspect.isawaitable(maybe):
                    await asyncio.wait_for(maybe, timeout=timeout)
            except (TimeoutError, asyncio.TimeoutError):
                logger.warning(
                    "code-spoken line playout timed out",
                    extra={"judge_event": "speech_timeout"},
                )
                return False
            except Exception:
                logger.warning("code-spoken line playout failed", exc_info=True)
                return False
        elif inspect.isawaitable(handle):
            try:
                await asyncio.wait_for(handle, timeout=timeout)
            except (TimeoutError, asyncio.TimeoutError):
                return False
            except Exception:
                return False
        else:
            return False
        if _speech_failed(handle, tts_errors_before):
            logger.warning(
                "code-spoken line did not play out",
                extra={"judge_event": "speech_failed"},
            )
            return False
        return True

    async def _code_say(text: str, *, purpose: str) -> bool:
        session = session_ref.get("session")
        if not text or session is None:
            return False
        activity["active_speech"] += 1
        _touch_activity()
        try:
            code_speech.register(text)
            _log_judge_event(
                "code_speech",
                caller_hash,
                purpose=purpose,
                text=_redact_for_log(text),
                text_chars=len(text),
            )
            tts_errors_before = tts_error_count["count"]
            try:
                handle = session.say(text)
            except Exception:
                logger.warning(
                    "code-spoken line failed to start",
                    extra={"purpose": purpose},
                    exc_info=True,
                )
                _log_judge_event(
                    "code_speech_failed",
                    caller_hash,
                    purpose=purpose,
                    reason="start_failed",
                )
                return False
            ok = await _wait_playout(handle, tts_errors_before=tts_errors_before)
            if not ok:
                _log_judge_event(
                    "code_speech_failed",
                    caller_hash,
                    purpose=purpose,
                    reason="playout_failed",
                )
            return ok
        finally:
            activity["active_speech"] -= 1
            _touch_activity()

    async def _speak_summary_then_farewell(decision: Any) -> None:
        session = session_ref.get("session")
        summary = decision.summary_text
        if session is None or not summary:
            return
        _set_audio_input_enabled(session, False)
        started = await _code_say(summary, purpose="summary")
        if not started:
            _log_judge_event(
                "summary_speech_failed",
                caller_hash,
                final_status=decision.final_status.value,
                summary_text=summary,
                summary_source="gated_result",
            )
            if not gate.finished:
                gate.mark_finished("summary_speech_failed")
            _log_final_once("summary_speech_failed")
            finish_event.set()
            return
        assistant_verbatim = any(
            _normalize_phrase(t) == _normalize_phrase(summary) for t in assistant_texts
        )
        gate.mark_summary_spoken()
        _log_judge_event(
            "summary_spoken",
            caller_hash,
            final_status=decision.final_status.value,
            gated_summary=decision.summary_text,
            summary_text=summary,
            spoken_summary=summary,
            summary_source="gated_result",
            summary_verbatim=summary == decision.summary_text,
            assistant_item_matched=assistant_verbatim,
        )
        farewell_script = build_judge_script(
            decision.summary_lang,
            item=config.item,
            store_name=config.store_name,
            hold_hours=config.hold_hours,
        )
        await _code_say(farewell_script.farewell, purpose="farewell")
        if not gate.finished:
            gate.mark_finished("completed")
        _log_final_once("completed")
        finish_event.set()

    async def _speak_silence_farewell_and_finish() -> None:
        session = session_ref.get("session")
        if session is not None:
            _set_audio_input_enabled(session, False)
        _log_judge_event(
            "silence_timeout",
            caller_hash,
            silence_timeout_sec=config.silence_timeout_sec,
            summary_spoken=gate.summary_spoken,
        )
        await _code_say(_current_script().farewell, purpose="silence_farewell")
        if not gate.finished:
            gate.mark_finished("silence_timeout")
        _log_final_once("silence_timeout")
        finish_event.set()

    def _on_assistant_text(text: str) -> None:
        normalized = _normalize_phrase(text)
        assistant_texts.append(normalized)
        _touch_activity()
        summary = gate.final_decision.summary_text if gate.final_decision else None
        matches_summary = bool(
            summary and normalized == _normalize_phrase(summary)
        )
        is_code_text = code_speech.allows(normalized)
        lower = normalized.lower()
        stock_claim = any(
            marker in lower
            for marker in ("in stock", "재고", "在庫", "can hold", "보류", "お取り置き")
        )
        ungated = stock_claim and not is_code_text and not matches_summary
        _log_judge_event(
            "assistant_speech",
            caller_hash,
            text=_redact_for_log(normalized),
            source="code" if (is_code_text or matches_summary) else "model",
            matches_gated_summary=matches_summary,
            ungated_stock_claim=ungated,
        )
        if ungated:
            logger.warning(
                "ungated model stock speech detected",
                extra={"judge_event": "ungated_model_speech"},
            )

    class JudgeRealtimeAgent(Agent):
        def __init__(self) -> None:
            super().__init__(instructions=realtime_instructions(config))

        def realtime_audio_output_node(
            self,
            audio: Any,
            model_settings: Any,
        ) -> Any:
            async def _drop_model_audio() -> Any:
                async for _frame in audio:
                    pass
                if False:
                    yield  # pragma: no cover

            return _drop_model_audio()

        def tts_node(
            self,
            text: Any,
            model_settings: Any,
        ) -> Any:
            def _synthesize(chunks: Any) -> Any:
                return Agent.default.tts_node(self, chunks, model_settings)

            async def _stream() -> Any:
                async for frame in gated_tts_node(
                    text,
                    synthesize=_synthesize,
                    whitelist=code_speech,
                    on_dropped=_on_tts_dropped,
                ):
                    yield frame

            return _stream()

        def transcription_node(
            self,
            text: Any,
            model_settings: Any,
        ) -> Any:
            async def _stream() -> Any:
                async for chunk in gated_transcription_node(
                    text,
                    whitelist=code_speech,
                    on_dropped=_on_transcript_dropped,
                ):
                    yield chunk

            return _stream()

        @function_tool
        async def record_stock_result(
            self,
            status: str,
            evidence_quote: str,
            hold: bool | None = None,
        ) -> Any:
            """Record the clerk's stock and hold outcome for the app gate."""
            _touch_activity()
            stale = not await await_transcript_sync(
                pending=_pending_turns,
                pending_event=transcript_pending_event,
                transcript_event=transcript_event,
                has_transcript=lambda: bool(gate.transcript),
            )
            call_language = transcript_language(
                gate.transcript, default=gate.caller_lang
            )
            verdict = await classifier.classify(
                gate.transcript,
                item=config.item,
                language=call_language,
            )
            if verdict.error:
                _log_judge_event(
                    "classifier_error",
                    caller_hash,
                    model=classifier.model,
                    error=verdict.error,
                    latency_ms=round(verdict.latency_ms, 1),
                    stock=verdict.stock.value,
                    hold=verdict.hold.value,
                    turns=len(gate.transcript),
                    language=call_language,
                )
            else:
                _log_judge_event(
                    "classifier_result",
                    caller_hash,
                    model=classifier.model,
                    latency_ms=round(verdict.latency_ms, 1),
                    stock=verdict.stock.value,
                    hold=verdict.hold.value,
                    reason=_redact_for_log(verdict.reason),
                    evidence_quote=_redact_for_log(verdict.evidence_quote),
                    turns=len(gate.transcript),
                    language=call_language,
                )
            decision = gate.record_stock_result(
                status,
                evidence_quote,
                hold,
                stale_transcript=stale,
                classifier=verdict,
            )
            _log_judge_event(
                "tool_result",
                caller_hash,
                tool_status=decision.tool_status.value,
                tool_status_valid=decision.tool_status_valid,
                hold=decision.hold,
                hold_valid=decision.hold_valid,
                evidence_quote_present=bool(str(evidence_quote or "").strip()),
                evidence_quote_chars=len(str(evidence_quote or "").strip()),
                evidence_quote=_redact_for_log(evidence_quote),
                stale_transcript=stale,
                committed_turns=committed_speech_turns,
                transcribed_turns=resolved_transcript_turns,
            )
            _log_judge_event(
                "gate_decision",
                caller_hash,
                final_status=decision.final_status.value,
                gate_reason=decision.gate_reason,
                agreement=decision.agreement,
                tool_status=decision.tool_status.value,
                tool_status_valid=decision.tool_status_valid,
                classifier_status=decision.classifier_status.value,
                classifier_hold=decision.classifier_hold.value,
                classifier_reason=_redact_for_log(decision.classifier_reason),
                classifier_error=decision.classifier_error,
                classifier_latency_ms=round(decision.classifier_latency_ms, 1),
                classifier_evidence_ok=decision.classifier_evidence_ok,
                vetoed=decision.vetoed,
                veto_reason=decision.veto_reason,
                veto_detail=_redact_for_log(decision.veto_detail),
                veto_injection=decision.veto_injection,
                evidence_ok=decision.evidence_ok,
                hold=decision.hold,
                hold_resolved=decision.hold_resolved,
                hold_unparsed=decision.hold_unparsed,
                needs_hold_question=decision.needs_hold_question,
                reask=decision.reask,
                summary_source="gated_result" if decision.summary_text else None,
            )
            if decision.hold_unparsed:
                _log_judge_event(
                    "hold_unparsed",
                    caller_hash,
                    final_status=decision.final_status.value,
                    hold=decision.hold,
                    gate_reason=decision.gate_reason,
                )
            if decision.needs_hold_question:
                hold_script = build_judge_script(
                    decision.summary_lang,
                    item=config.item,
                    store_name=config.store_name,
                    hold_hours=config.hold_hours,
                )
                _spawn_task(
                    _code_say(hold_script.ask_hold, purpose="ask_hold"),
                    "ask_hold_speech",
                )
            elif decision.summary_text:
                code_end_task_ref["task"] = _spawn_task(
                    _speak_summary_then_farewell(decision),
                    "summary_speech",
                )
            elif decision.reask:
                reask_script = build_judge_script(
                    decision.summary_lang,
                    item=config.item,
                    store_name=config.store_name,
                    hold_hours=config.hold_hours,
                )
                _spawn_task(
                    _code_say(reask_script.ask_item, purpose="reask"),
                    "reask_speech",
                )
            return ToolResult(decision.to_json(), reply_required=False)

        @function_tool
        async def finish_call(
            self,
            reason: str = "completed",
        ) -> Any:
            """End the call after the code has spoken the gated summary."""
            _touch_activity()
            near_cap = call_deadline - loop.time() <= 5.0
            result = gate.request_finish(reason or "completed", near_cap=near_cap)
            _log_judge_event(
                "finish_call",
                caller_hash,
                ok=bool(result.get("ok")),
                reason=reason or "completed",
                near_cap=near_cap,
                summary_spoken=gate.summary_spoken,
            )
            if result.get("ok"):
                _log_final_once(gate.end_reason or reason or "completed")
                end_task = code_end_task_ref.get("task")
                if end_task is None or end_task.done():
                    finish_event.set()
            return ToolResult(json.dumps(result), reply_required=False)

    def _on_user_transcribed(ev: Any) -> None:
        if not bool(getattr(ev, "is_final", True)):
            return
        raw_item_id = getattr(ev, "item_id", None)
        item_id = str(raw_item_id) if raw_item_id else None
        text = str(getattr(ev, "transcript", "") or "")
        _record_user_text(text, getattr(ev, "language", None), item_id=item_id)
        _resolve_transcript_turn(item_id)

    def _on_user_state(ev: Any) -> None:
        old_state = str(getattr(ev, "old_state", "") or "")
        new_state = str(getattr(ev, "new_state", "") or "")
        _log_judge_event(
            "user_state",
            caller_hash,
            from_state=old_state,
            to_state=new_state,
        )
        if new_state == "speaking":
            _touch_activity()
        if old_state == "speaking" and new_state == "listening":
            _note_speech_committed()
            _touch_activity()

    def _on_conversation_item(ev: Any) -> None:
        item = getattr(ev, "item", None)
        role, text = _extract_item_text(item)
        clean = (text or "").strip()
        if role == "user":
            raw_item_id = getattr(item, "id", None)
            item_id = str(raw_item_id) if raw_item_id else None
            if item_id and item_id in resolved_item_ids:
                return
            if clean:
                _record_user_text(
                    clean,
                    getattr(item, "language", None),
                    item_id=item_id,
                )
                _resolve_transcript_turn(item_id)
            return
        if role == "assistant" and clean:
            _on_assistant_text(clean)

    def _on_agent_state(ev: Any) -> None:
        old_state = str(getattr(ev, "old_state", "") or "")
        new_state = str(getattr(ev, "new_state", "") or "")
        _log_judge_event(
            "state_transition",
            caller_hash,
            from_stage=old_state,
            to_stage=new_state,
        )
        if new_state == "speaking":
            _touch_activity()

    def _on_session_close(ev: Any) -> None:
        closed_event.set()
        if not final_logged.is_set():
            _log_final_once("participant_disconnected")

    rt_kwargs: dict[str, Any] = {
        "voice": settings.voice,
        "speed": settings.speed,
        "reasoning": RealtimeReasoning(effort=settings.reasoning_effort),
        "turn_detection": ServerVad(
            type="server_vad",
            threshold=settings.vad_threshold,
            prefix_padding_ms=settings.prefix_padding_ms,
            silence_duration_ms=settings.silence_duration_ms,
            create_response=True,
            interrupt_response=settings.barge_in,
        ),
        "input_audio_noise_reduction": settings.noise_reduction,
        "input_audio_transcription": AudioTranscription(
            model=settings.transcription_model,
            **(
                {"language": settings.transcription_language}
                if settings.transcription_language
                else {}
            ),
        ),
    }
    agent = JudgeRealtimeAgent()
    rt_model = RealtimeModel(settings.model, **rt_kwargs)
    session = AgentSession(
        llm=rt_model,
        tts=tts,
        turn_handling={"turn_detection": "realtime_llm"},
    )
    session_ref["session"] = session
    session.on("user_input_transcribed", _on_user_transcribed)
    session.on("user_state_changed", _on_user_state)
    session.on("conversation_item_added", _on_conversation_item)
    session.on("agent_state_changed", _on_agent_state)
    session.on("error", _on_session_error)
    session.on("close", _on_session_close)

    try:
        _set_audio_input_enabled(session, False)
        await session.start(agent=agent, room=ctx.room)
        _log_judge_event(
            "state_transition",
            caller_hash,
            from_stage="prewarm",
            to_stage="opening",
        )
        opening = fixed_opening_text(config)
        warmup_task = asyncio.create_task(
            classifier.warmup(item=config.item, language="en-US"),
            name="classifier_warmup",
        )
        opening_ok = await _code_say(opening, purpose="opening")
        try:
            warm = await warmup_task
            warmup_task = None
            _log_judge_event(
                "classifier_warmup",
                caller_hash,
                model=classifier.model,
                error=warm.error,
                latency_ms=round(warm.latency_ms, 1),
            )
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        if not opening_ok:
            _log_judge_event("opening_speech_failed", caller_hash)
            if not gate.finished:
                gate.mark_finished("opening_speech_failed")
            _log_final_once("opening_speech_failed")
            finish_event.set()
        else:
            _set_audio_input_enabled(session, True)
            _touch_activity()
            _log_judge_event(
                "state_transition",
                caller_hash,
                from_stage="opening",
                to_stage="listening",
            )

            finish_task = asyncio.create_task(finish_event.wait())
            closed_task = asyncio.create_task(closed_event.wait())
            silence_timeout = float(config.silence_timeout_sec)
            try:
                while True:
                    if finish_task.done() or closed_task.done():
                        break
                    now = loop.time()
                    remaining_cap = call_deadline - now
                    if remaining_cap <= 0:
                        _log_final_once("max_duration_timeout")
                        break
                    if activity["active_speech"] <= 0:
                        remaining_silence = silence_timeout - (now - activity["last"])
                        if remaining_silence <= 0:
                            await _speak_silence_farewell_and_finish()
                            break
                    else:
                        remaining_silence = silence_timeout
                    timeout = min(remaining_cap, max(0.05, remaining_silence), 0.25)
                    done, _pending = await asyncio.wait(
                        {finish_task, closed_task},
                        timeout=timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if finish_task in done or closed_task in done:
                        break
            finally:
                for task in (finish_task, closed_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(finish_task, closed_task, return_exceptions=True)
            if not finish_event.is_set():
                if closed_event.is_set():
                    _log_final_once("participant_disconnected")
                else:
                    _log_final_once("max_duration_timeout")
            else:
                await asyncio.sleep(1.5)
    except asyncio.CancelledError:
        _log_final_once("cancelled")
        raise
    except Exception:
        _log_final_once("error")
        raise
    finally:
        if warmup_task is not None and not warmup_task.done():
            warmup_task.cancel()
            await asyncio.gather(warmup_task, return_exceptions=True)
        for task in list(background_tasks):
            if not task.done():
                task.cancel()
        if background_tasks:
            await asyncio.gather(*list(background_tasks), return_exceptions=True)
        try:
            await asyncio.wait_for(session.aclose(), timeout=5.0)
        except Exception:
            pass
        try:
            await classifier.aclose()
        except Exception:
            pass
        await _hangup_room(ctx)


async def _run_mock_store_voice(
    ctx: Any,
    config: JudgeLineConfig,
    meta: dict[str, Any],
    caller_number: str,
) -> None:
    raw_lang = str(meta.get("lang") or os.getenv("SANDBOX_IVR_LANG", "en-US")).strip()
    raw_outcome = str(meta.get("outcome") or os.getenv("SANDBOX_IVR_OUTCOME", "confirmed")).strip().lower()
    outcome = raw_outcome if raw_outcome in ("confirmed", "denied", "uncertain") else "confirmed"
    mock_reply = str(meta.get("mock_reply", "")).strip()
    hold_delay_sec = _parse_duration(
        meta.get("hold_delay_sec", os.getenv("SANDBOX_IVR_HOLD_DELAY_SEC", "2.0")),
        2.0,
        maximum=30.0,
    )
    machine = SandboxIvrStateMachine(lang=raw_lang, outcome=outcome)  # type: ignore[arg-type]
    script = get_sandbox_script(raw_lang)
    sandbox_guard = JudgeLineGuard(
        config,
        ledger_path=os.getenv(
            "JUDGE_LINE_SANDBOX_GUARD_LEDGER",
            "/tmp/voice-inquiry-sandbox-guard.json",
        ),
        ledger_salt=config.ledger_salt,
    )
    sandbox_guard.initialize_ledger()
    sandbox_decision = sandbox_guard.authorize_inbound(caller_number)
    if not sandbox_decision.allowed:
        logger.warning(
            "sandbox IVR rate cap denied call",
            extra={"reason": sandbox_decision.reason},
        )
        blocked_voice = LiveVoiceCall(ctx, config, tts_only=True)
        await blocked_voice.start()
        try:
            await blocked_voice.say(build_judge_script(raw_lang).blocked)
        finally:
            await blocked_voice.close()
            await blocked_voice.delete_room()
        return
    voice = LiveVoiceCall(ctx, config)
    await voice.start()
    human_task: asyncio.Task[Any] | None = None
    answer_done = False
    try:
        opening = machine.start()
        await voice.say(opening.text)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + float(config.max_call_seconds)
        while loop.time() < deadline and not voice.closed.is_set():
            remaining = max(0.0, deadline - loop.time())
            event_task = asyncio.create_task(voice.wait_event(min(remaining, 1.0)))
            wait_set: set[asyncio.Task[Any]] = {event_task}
            if human_task is not None:
                wait_set.add(human_task)
            done, pending = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                if task is event_task:
                    task.cancel()
            if human_task is not None and human_task in done:
                await human_task
                human_task = None
                turn = machine.advance_hold_to_human()
                await voice.say(turn.text)
                continue
            if event_task not in done:
                await asyncio.sleep(0.05)
                continue
            event = event_task.result()
            if event is None:
                await asyncio.sleep(0.1)
                continue
            kind, payload = event
            if kind == "dtmf":
                turn = machine.handle_dtmf(payload)
                await voice.say(turn.text)
                if turn.stage == SandboxIvrStage.HOLD_MUSIC:
                    async def _pickup_later() -> None:
                        await asyncio.sleep(hold_delay_sec)
                    human_task = asyncio.create_task(_pickup_later())
                if turn.ended:
                    await asyncio.sleep(1.5)
                    break
                continue
            if machine.stage not in (
                SandboxIvrStage.HUMAN_GREETING,
                SandboxIvrStage.ANSWERED,
            ):
                continue
            turn = machine.handle_caller_speech(payload)
            if turn.ended:
                answer_done = True
                await voice.say(turn.text)
                await asyncio.sleep(4.0)
                break
            if answer_done:
                continue
            answer_done = True
            await voice.say(mock_reply or turn.text)
        if human_task is not None:
            human_task.cancel()
        await voice.close()
        await voice.delete_room()
    except asyncio.CancelledError:
        if human_task is not None:
            human_task.cancel()
        await voice.close()
        raise


async def live_entrypoint(ctx: Any, role: str) -> None:
    """LiveKit entrypoint used by both deployed agents when live mode is enabled."""
    config = JudgeLineConfig.from_env()
    if not config.live_mode:
        logger.error("JUDGE_LINE_LIVE_MODE is not enabled; refusing live voice path")
        return
    meta = parse_job_metadata(getattr(getattr(ctx, "job", None), "metadata", ""))
    await ctx.connect()
    mode = str(meta.get("mode", "")).strip().lower()
    if role == "inquiry":
        if mode == "loopback":
            await _run_loopback_inquiry(ctx, config, meta)
            return
        if mode == "judge":
            caller = str(meta.get("caller_number") or "webrtc-judge").strip()
            await _run_judge_mode(ctx, config, caller)
            return
        try:
            caller, _participant = await _wait_for_sip_caller(ctx)
        except (TimeoutError, asyncio.TimeoutError):
            return
        route = route_inbound_call(caller, config.outbound_number)
        if route == "sandbox_ivr":
            return
        await _run_judge_mode(ctx, config, caller)
        return
    if role == "sandbox":
        if mode == "mock_store":
            caller = str(meta.get("caller_number") or "webrtc-mock").strip()
            await _run_mock_store_voice(ctx, config, meta, caller)
            return
        try:
            caller, _participant = await _wait_for_sip_caller(ctx)
        except (TimeoutError, asyncio.TimeoutError):
            return
        route = route_inbound_call(caller, config.outbound_number)
        if route != "sandbox_ivr":
            return
        await _run_mock_store_voice(ctx, config, meta, caller)
        return


def agent_entrypoint(role: str) -> Any:
    async def _entrypoint(ctx: Any) -> None:
        await live_entrypoint(ctx, role)

    return _entrypoint
