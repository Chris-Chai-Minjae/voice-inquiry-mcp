"""LiveKit Cloud voice runtime for the judge line, mock store IVR, and loopback."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
from datetime import timedelta
from typing import Any

from voice_inquiry_mcp.adapters.sandbox_ivr_agent import (
    SandboxIvrStage,
    SandboxIvrStateMachine,
    get_sandbox_script,
)
from voice_inquiry_mcp.adapters.livekit_agent import (
    InquiryJobPayload,
    InquirySessionRuntime,
    LiveKitAgentConfig,
    dtmf_code_for_digit,
    run_outbound_realtime_session,
)
from voice_inquiry_mcp.extractor import extraction_from_gate_outcome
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
    RealtimeAnswerGate,
    RealtimeVoiceSettings,
    await_transcript_sync,
    evaluate_stock_answer,
    farewell_reply_instructions,
    normalize_evidence,
    opening_reply_instructions,
    outbound_realtime_instructions,
    realtime_instructions,
    realtime_model_kwargs,
    set_audio_input_enabled,
    summary_matches_text,
)
from voice_inquiry_mcp.models import SafetyCheckResult
from voice_inquiry_mcp.redaction import redact_numbers
from voice_inquiry_mcp.safety import PreDialGuard

try:
    from livekit.agents import RunContext  # type: ignore  # noqa: F401
except Exception:
    RunContext = Any  # type: ignore  # noqa: F401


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


async def _await_speech_handle(handle: Any, timeout: float = 15.0) -> bool:
    if handle is None:
        return False
    try:
        if inspect.isawaitable(handle):
            await asyncio.wait_for(handle, timeout=timeout)
            return True
        wait_fn = getattr(handle, "wait_for_playout", None)
        if callable(wait_fn):
            maybe = wait_fn()
            if inspect.isawaitable(maybe):
                await asyncio.wait_for(maybe, timeout=timeout)
            return True
    except Exception:
        logger.warning("model speech wait failed", exc_info=True)
        return False
    return False


async def _publish_room_dtmf(room: Any, digit: str) -> None:
    try:
        await room.local_participant.publish_dtmf(
            code=dtmf_code_for_digit(digit), digit=digit
        )
    except Exception:
        logger.warning("failed to publish DTMF", exc_info=True)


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

    from livekit.agents import Agent, AgentSession, function_tool
    from livekit.agents.inference.realtime import RealtimeModel

    settings = RealtimeVoiceSettings.from_env()
    gate = RealtimeAnswerGate(config, caller_lang=flow.lang)
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    deadline = started_at + max(0.0, flow.remaining_seconds())
    finish_event = asyncio.Event()
    closed_event = asyncio.Event()
    transcript_event = asyncio.Event()
    transcript_pending_event = asyncio.Event()
    transcript_pending_event.set()
    committed_speech_turns = 0
    resolved_transcript_turns = 0
    recorded_item_ids: set[str] = set()
    resolved_item_ids: set[str] = set()
    last_recorded_text = {"text": "", "at": 0.0}
    assistant_texts: list[str] = []
    state: dict[str, Any] = {"pending_answer": ""}
    background_tasks: set[asyncio.Task[Any]] = set()

    def _spawn_task(coro: Any, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)
        return task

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
        ts_ms = int((now - started_at) * 1000)
        if flow.stage in (LoopbackStage.IVR_NAVIGATION, LoopbackStage.HOLD):
            update = flow.observe_callee_text(clean, timestamp_ms=ts_ms)
            if update.dtmf_digit:
                _spawn_task(
                    _publish_room_dtmf(ctx.room, update.dtmf_digit),
                    "loopback_dtmf",
                )
            if (
                flow.stage == LoopbackStage.AWAIT_ANSWER
                and update.prompt is not None
                and update.prompt.kind == "ask_item"
            ):
                gate.record_callee_turn(clean, language=flow.lang)
        elif flow.stage == LoopbackStage.AWAIT_ANSWER:
            flow._append_callee_turn(clean, ts_ms)
            gate.record_callee_turn(clean, language=flow.lang)
            state["pending_answer"] = clean
        transcript_event.set()
        return True

    def _on_assistant_text(text: str) -> None:
        clean = " ".join((text or "").split())
        if not clean:
            return
        decision = gate.final_decision
        summary = decision.summary_text if decision else None
        assistant_texts.append(clean)
        logger.info(
            "loopback assistant speech",
            extra={
                "judge_event": "assistant_speech",
                "text": _redact_for_log(clean),
                "source": "model",
                "matches_recorded_summary": bool(
                    summary and summary_matches_text(summary, clean)
                ),
                "has_recorded_result": decision is not None,
            },
        )
        pending_finish: str | None = None
        if summary and summary_matches_text(summary, clean) and not gate.summary_spoken:
            pending_finish = gate.mark_summary_spoken()
            logger.info(
                "loopback summary_spoken",
                extra={
                    "judge_event": "summary_spoken",
                    "final_status": decision.final_status.value if decision else None,
                    "recorded_summary": _redact_for_log(summary),
                    "spoken_summary": _redact_for_log(clean),
                    "summary_matches_result": True,
                },
            )
        if pending_finish is not None:
            logger.info(
                "loopback finish_call",
                extra={
                    "judge_event": "finish_call",
                    "ok": True,
                    "reason": pending_finish,
                    "near_cap": False,
                    "summary_spoken": gate.summary_spoken,
                    "error": None,
                    "after_summary": True,
                },
            )
            finish_event.set()

    def _on_user_transcribed(ev: Any) -> None:
        if not bool(getattr(ev, "is_final", True)):
            return
        raw_item_id = getattr(ev, "item_id", None)
        item_id = str(raw_item_id) if raw_item_id else None
        _record_user_text(
            str(getattr(ev, "transcript", "") or ""),
            getattr(ev, "language", None),
            item_id=item_id,
        )
        _resolve_transcript_turn(item_id)

    def _on_user_state(ev: Any) -> None:
        old_state = str(getattr(ev, "old_state", "") or "")
        new_state = str(getattr(ev, "new_state", "") or "")
        if old_state == "speaking" and new_state == "listening":
            _note_speech_committed()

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

    def _on_session_close(_ev: Any) -> None:
        closed_event.set()

    class LoopbackRealtimeAgent(Agent):
        def __init__(self) -> None:
            super().__init__(instructions=outbound_realtime_instructions(config))

        @function_tool
        async def record_stock_answer(
            self,
            stock: str,
            hold: str,
            evidence_quote: str,
            reason: str,
        ) -> str:
            """Record the clerk's stock and hold answer. Returns the result and the exact line to say."""
            stale = not await await_transcript_sync(
                pending=_pending_turns,
                pending_event=transcript_pending_event,
                transcript_event=transcript_event,
                has_transcript=lambda: bool(gate.transcript),
            )
            decision = gate.record_answer(
                stock,
                hold,
                evidence_quote,
                reason,
                stale_transcript=stale,
                allow_hold_question=True,
            )
            flow.apply_stock_answer(
                stock=stock,
                hold=hold,
                evidence_quote=evidence_quote,
                reason=reason,
            )
            logger.info(
                "loopback tool_result",
                extra={
                    "judge_event": "tool_result",
                    "final_status": decision.final_status.value,
                    "gate_reason": decision.gate_reason,
                    "schema_valid": decision.schema_valid,
                    "evidence_match": decision.evidence_match,
                    "hold": decision.hold,
                    "evidence_quote": redact_numbers(evidence_quote, max_chars=1200),
                },
            )
            return decision.to_json()

        @function_tool
        async def finish_call(
            self,
            context: RunContext,
            reason: str = "completed",
        ) -> str:
            """End the call."""
            from livekit.agents import StopResponse

            wait_fn = getattr(context, "wait_for_playout", None)
            if callable(wait_fn):
                try:
                    maybe = wait_fn()
                    if inspect.isawaitable(maybe):
                        await asyncio.wait_for(maybe, timeout=10.0)
                except Exception:
                    pass
            near_cap = deadline - loop.time() <= 5.0
            result = gate.request_finish(reason or "completed", near_cap=near_cap)
            logger.info(
                "loopback finish_call",
                extra={
                    "judge_event": "finish_call",
                    "ok": bool(result.get("ok")),
                    "reason": reason or "completed",
                    "near_cap": near_cap,
                    "summary_spoken": gate.summary_spoken,
                },
            )
            if result.get("ok"):
                finish_event.set()
                raise StopResponse()
            return json.dumps(result)

    rt_model = RealtimeModel(settings.model, **realtime_model_kwargs(settings))
    session = AgentSession(
        llm=rt_model,
        turn_handling={"turn_detection": "realtime_llm"},
    )
    session.on("user_input_transcribed", _on_user_transcribed)
    session.on("user_state_changed", _on_user_state)
    session.on("conversation_item_added", _on_conversation_item)
    session.on("close", _on_session_close)

    room = getattr(ctx, "room", None)
    room_on = getattr(room, "on", None)
    if callable(room_on):

        def _on_room_disconnected(*_args: Any, **_kwargs: Any) -> None:
            closed_event.set()

        room_on("disconnected", _on_room_disconnected)

    try:
        set_audio_input_enabled(session, False)
        await session.start(agent=LoopbackRealtimeAgent(), room=room)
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
                code = (
                    getattr(exc, "sip_status_code", None)
                    or getattr(exc, "sip_status", None)
                    or 480
                )
                flow.record_sip_failure(int(code), str(exc))
                logger.warning("outbound SIP leg failed", extra={"sip_status": code})
                return
            except Exception:
                logger.exception("outbound SIP call failed")
                flow.record_sip_failure(480, "outbound SIP call failed")
                return
        set_audio_input_enabled(session, True)
        finish_task = asyncio.create_task(finish_event.wait())
        closed_task = asyncio.create_task(closed_event.wait())
        try:
            while True:
                if finish_task.done() or closed_task.done():
                    break
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                await asyncio.wait(
                    {finish_task, closed_task},
                    timeout=min(remaining, 0.25),
                    return_when=asyncio.FIRST_COMPLETED,
                )
        finally:
            for task in (finish_task, closed_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(finish_task, closed_task, return_exceptions=True)

        final_decision = gate.final_decision
        if final_decision is None:
            final_decision = evaluate_stock_answer(
                flow.transcript,
                stock=None,
                config=config,
                caller_lang=flow.lang,
                allow_hold_question=False,
            )
        flow._extraction = extraction_from_gate_outcome(
            final_decision, flow.transcript, caller_lang=flow.lang
        )
        flow.call_result = flow._build_call_result(flow._extraction)
        if gate.summary_spoken:
            spoken_farewell = assistant_texts[-1] if assistant_texts else ""
            flow.etiquette.record_agent_turn(spoken_farewell, playback_completed=True)
            hangup_decision = flow.etiquette.can_end_call()
            logger.info(
                "loopback farewell",
                extra={
                    "judge_event": "assistant_speech",
                    "text": _redact_for_log(spoken_farewell),
                    "source": "model",
                    "farewell_playback_completed": True,
                    "farewell_verified": bool(hangup_decision.allowed),
                },
            )
        else:
            flow.etiquette.mark_remote_hangup()
            hangup_decision = flow.etiquette.can_end_call(remote_hangup=True)
        flow.hangup_decision = hangup_decision
        flow.stage = LoopbackStage.ENDED
        if hangup_decision.wait_sec > 0:
            await asyncio.sleep(hangup_decision.wait_sec)
        flow.call_result = flow._finalize_call_result(flow.call_result, hangup_decision)
        logger.info(
            "loopback final_result",
            extra={
                "judge_event": "final_result",
                "final_status": flow.call_result.status.value
                if flow.call_result
                else None,
                "summary_spoken": gate.summary_spoken,
                "end_reason": "completed" if finish_event.is_set() else "timeout",
                "ivr_digits": "".join(flow.ivr_digits),
            },
        )
        await asyncio.sleep(0.5)
    finally:
        for task in list(background_tasks):
            if not task.done():
                task.cancel()
        if background_tasks:
            await asyncio.gather(*list(background_tasks), return_exceptions=True)
        try:
            await asyncio.wait_for(session.aclose(), timeout=5.0)
        except Exception:
            pass
        await _hangup_room(ctx)


def _log_judge_event(judge_event: str, caller_hash: str, **fields: Any) -> None:
    payload: dict[str, Any] = {
        "judge_event": judge_event,
        "caller_hash": caller_hash,
    }
    payload.update(fields)
    logger.info("judge call event", extra=payload)


def _set_audio_input_enabled(session: Any, enabled: bool) -> None:
    set_audio_input_enabled(session, enabled)


def _redact_for_log(value: Any) -> str:
    return redact_numbers(value, max_chars=1200)


def _ledger_salt_is_valid(salt: str | None) -> bool:
    clean = (salt or "").strip()
    return bool(clean) and clean != JUDGE_LEDGER_SALT_DEFAULT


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


async def _hangup_room(ctx: Any) -> None:
    delete_room = getattr(ctx, "delete_room", None)
    if not callable(delete_room):
        return
    try:
        await asyncio.wait_for(delete_room(), timeout=5.0)
    except Exception:
        logger.warning("failed to hang up room", exc_info=True)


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
        per_caller_daily_limit=guard.per_caller_daily_limit,
        global_daily_limit=guard.global_daily_limit,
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
        try:
            await voice.start()
            try:
                await voice.say(blocked_text)
                await asyncio.sleep(1.0)
            finally:
                await voice.close()
                await voice.delete_room()
        except Exception:
            logger.warning("blocked call message unavailable", exc_info=True)
            await _hangup_room(ctx)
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

    from livekit.agents import Agent, AgentSession, function_tool
    from livekit.agents.inference.realtime import RealtimeModel

    loop = asyncio.get_running_loop()
    call_started_at = loop.time()
    call_deadline = call_started_at + float(config.max_call_seconds)
    gate = RealtimeAnswerGate(config, caller_lang="en-US")
    finish_event = asyncio.Event()
    closed_event = asyncio.Event()
    transcript_event = asyncio.Event()
    transcript_pending_event = asyncio.Event()
    transcript_pending_event.set()
    final_logged = asyncio.Event()
    session_ref: dict[str, Any] = {"session": None}
    activity = {"last": call_started_at}
    background_tasks: set[asyncio.Task[Any]] = set()
    recorded_item_ids: set[str] = set()
    resolved_item_ids: set[str] = set()
    committed_speech_turns = 0
    resolved_transcript_turns = 0
    last_recorded_text = {"text": "", "at": 0.0}
    assistant_texts: list[str] = []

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
            final_status = str(payload.get("final_status") or "uncertain")
        if summary_text is None:
            summary_text = payload.get("summary_text")
        gate.end_reason = end_reason
        _log_judge_event(
            "final_result",
            caller_hash,
            final_status=final_status,
            recorded_stock=payload.get("recorded_stock"),
            gate_reason=payload.get("gate_reason"),
            hold=payload.get("hold"),
            hold_label=payload.get("hold_label"),
            summary_text=summary_text,
            summary_spoken=gate.summary_spoken,
            end_reason=end_reason,
            stage="ended",
            tool_calls=len(gate.tool_results),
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

    def _on_assistant_text(text: str) -> None:
        normalized = " ".join((text or "").split())
        if not normalized:
            return
        assistant_texts.append(normalized)
        _touch_activity()
        decision = gate.final_decision
        summary = decision.summary_text if decision else None
        matches_summary = bool(summary and summary_matches_text(summary, normalized))
        pending_finish: str | None = None
        if matches_summary and not gate.summary_spoken:
            pending_finish = gate.mark_summary_spoken()
            _log_judge_event(
                "summary_spoken",
                caller_hash,
                final_status=decision.final_status.value if decision else None,
                recorded_status=decision.stock if decision else None,
                hold=decision.hold if decision else None,
                hold_label=decision.hold_label if decision else None,
                recorded_summary=_redact_for_log(summary),
                spoken_summary=_redact_for_log(normalized),
                summary_verbatim=bool(
                    summary
                    and normalize_evidence(summary) == normalize_evidence(normalized)
                ),
                summary_matches_result=True,
            )
        _log_judge_event(
            "assistant_speech",
            caller_hash,
            text=_redact_for_log(normalized),
            source="model",
            matches_recorded_summary=matches_summary,
            has_recorded_result=decision is not None,
        )
        if pending_finish is not None:
            _log_judge_event(
                "finish_call",
                caller_hash,
                ok=True,
                reason=pending_finish,
                near_cap=False,
                summary_spoken=gate.summary_spoken,
                error=None,
                after_summary=True,
            )
            _log_final_once(pending_finish)
            finish_event.set()

    class JudgeRealtimeAgent(Agent):
        def __init__(self) -> None:
            super().__init__(instructions=realtime_instructions(config))

        @function_tool
        async def record_stock_answer(
            self,
            stock: str,
            hold: str,
            evidence_quote: str,
            reason: str,
        ) -> str:
            """Record the clerk's stock and hold answer. Returns the result and the exact line to say."""
            _touch_activity()
            stale = not await await_transcript_sync(
                pending=_pending_turns,
                pending_event=transcript_pending_event,
                transcript_event=transcript_event,
                has_transcript=lambda: bool(gate.transcript),
            )
            decision = gate.record_answer(
                stock,
                hold,
                evidence_quote,
                reason,
                stale_transcript=stale,
                allow_hold_question=True,
            )
            _log_judge_event(
                "tool_result",
                caller_hash,
                tool_stock=decision.stock,
                tool_hold=decision.hold_label,
                schema_valid=decision.schema_valid,
                evidence_match=decision.evidence_match,
                evidence_quote_present=bool(evidence_quote),
                evidence_quote_chars=len(str(evidence_quote or "")),
                evidence_quote=_redact_for_log(evidence_quote),
                reason=_redact_for_log(reason),
                stale_transcript=stale,
                committed_turns=committed_speech_turns,
                transcribed_turns=resolved_transcript_turns,
            )
            _log_judge_event(
                "gate_decision",
                caller_hash,
                final_status=decision.final_status.value,
                gate_reason=decision.gate_reason,
                schema_valid=decision.schema_valid,
                evidence_match=decision.evidence_match,
                hold=decision.hold,
                hold_label=decision.hold_label,
                needs_hold_question=decision.needs_hold_question,
                summary_lang=decision.summary_lang,
                closing_summary=decision.summary_text,
                transcript_turns=decision.transcript_turns,
            )
            return decision.to_json()

        @function_tool
        async def finish_call(
            self,
            context: RunContext,
            reason: str = "completed",
        ) -> str:
            """End the call."""
            from livekit.agents import StopResponse

            _touch_activity()
            wait_fn = getattr(context, "wait_for_playout", None)
            if callable(wait_fn):
                try:
                    maybe = wait_fn()
                    if inspect.isawaitable(maybe):
                        await asyncio.wait_for(maybe, timeout=10.0)
                except Exception:
                    pass
            near_cap = call_deadline - loop.time() <= 5.0
            result = gate.request_finish(reason or "completed", near_cap=near_cap)
            _log_judge_event(
                "finish_call",
                caller_hash,
                ok=bool(result.get("ok")),
                reason=reason or "completed",
                near_cap=near_cap,
                summary_spoken=gate.summary_spoken,
                error=result.get("error"),
            )
            if result.get("ok"):
                _log_final_once(gate.end_reason or reason or "completed")
                finish_event.set()
                raise StopResponse()
            return json.dumps(result)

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

    def _on_session_error(ev: Any) -> None:
        error = getattr(ev, "error", None)
        _log_judge_event(
            "session_error",
            caller_hash,
            error_type=type(error).__name__ if error is not None else None,
        )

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
        if session is not None:
            try:
                reply = session.generate_reply(
                    instructions=farewell_reply_instructions(),
                    tool_choice="none",
                )
                await _await_speech_handle(reply, timeout=8.0)
            except Exception:
                logger.warning("silence farewell reply failed", exc_info=True)
        if not gate.finished:
            gate.mark_finished("silence_timeout")
        _log_final_once("silence_timeout")
        finish_event.set()

    rt_kwargs = realtime_model_kwargs(settings)
    agent = JudgeRealtimeAgent()
    rt_model = RealtimeModel(settings.model, **rt_kwargs)
    session = AgentSession(
        llm=rt_model,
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
        opening_ok = False
        try:
            reply = session.generate_reply(
                instructions=opening_reply_instructions(config),
                tool_choice="none",
            )
            opening_ok = await _await_speech_handle(reply, timeout=15.0)
        except Exception:
            logger.warning("opening reply failed", exc_info=True)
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
                    remaining_silence = silence_timeout - (now - activity["last"])
                    if remaining_silence <= 0:
                        await _speak_silence_farewell_and_finish()
                        break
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
        for task in list(background_tasks):
            if not task.done():
                task.cancel()
        if background_tasks:
            await asyncio.gather(*list(background_tasks), return_exceptions=True)
        try:
            await asyncio.wait_for(session.aclose(), timeout=5.0)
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
        if mode in ("outbound", "inquiry_runtime"):
            room_name = str(getattr(getattr(ctx, "room", None), "name", "") or "").strip()
            payload = InquiryJobPayload(
                session_id=str(meta.get("session_id") or room_name or "outbound-test").strip(),
                target_number=str(meta.get("target_number") or "webrtc-mock-store").strip(),
                target_name=str(meta.get("target_name") or config.store_name).strip(),
                item=str(meta.get("item") or config.item).strip(),
                lang=str(meta.get("lang") or "en-US").strip(),
                caller_lang=str(meta.get("caller_lang") or "en-US").strip(),
                dry_run=bool(meta.get("dry_run", False)),
            )
            runtime = InquirySessionRuntime(
                payload=payload,
                config=LiveKitAgentConfig.from_env(),
            )
            logger.info(
                "outbound test-room mode; no SIP dial",
                extra={"judge_event": "outbound_webrtc"},
            )
            await run_outbound_realtime_session(ctx, runtime)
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
