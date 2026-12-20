"""LiveKit Cloud voice runtime for the judge line, mock store IVR, and PSTN loopback."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import timedelta
from typing import Any

from voice_inquiry_mcp.adapters.sandbox_ivr_agent import (
    SandboxIvrStage,
    SandboxIvrStateMachine,
    get_sandbox_script,
)
from voice_inquiry_mcp.adapters.livekit_agent import dtmf_code_for_digit
from voice_inquiry_mcp.etiquette import EtiquetteGate
from voice_inquiry_mcp.judge_line import (
    JudgeLineConfig,
    JudgeLineFlow,
    JudgeLineGuard,
    JudgeStage,
    LoopbackInquiryFlow,
    build_judge_script,
    caller_from_sip_attributes,
    route_inbound_call,
)
from voice_inquiry_mcp.models import SafetyCheckResult
from voice_inquiry_mcp.safety import PreDialGuard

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

    target_number = str(
        meta.get("target_number") or meta.get("judge_number") or config.judge_number or ""
    ).strip()
    if not target_number or not config.sip_outbound_trunk_id:
        logger.error("loopback metadata/trunk missing; cannot place PSTN call")
        return
    flow = LoopbackInquiryFlow(config=config, target_number=target_number)
    flow.start()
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
        await voice.close()
        await voice.delete_room()
        return
    except Exception:
        logger.exception("outbound SIP call failed")
        flow.record_sip_failure(480, "outbound SIP call failed")
        await voice.close()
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
            update = flow.observe_callee_text(text)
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
        await voice.close()
        await voice.delete_room()
    except asyncio.CancelledError:
        await voice.close()
        raise


def _log_judge_event(judge_event: str, caller_hash: str, **fields: Any) -> None:
    payload: dict[str, Any] = {
        "judge_event": judge_event,
        "caller_hash": caller_hash,
    }
    payload.update(fields)
    logger.info("judge call event", extra=payload)


def _log_stage(
    flow: JudgeLineFlow,
    caller_hash: str,
    from_stage: str,
    *,
    judge_event: str = "state_transition",
    **fields: Any,
) -> None:
    _log_judge_event(
        judge_event,
        caller_hash,
        from_stage=from_stage,
        to_stage=flow.stage.value,
        **fields,
    )


def _log_extraction(flow: JudgeLineFlow, caller_hash: str, update: Any) -> None:
    extraction = getattr(update, "extraction", None)
    if extraction is None:
        return
    _log_judge_event(
        "extraction",
        caller_hash,
        turn=sum(1 for turn in flow.transcript if turn.speaker == "callee"),
        status=extraction.status.value,
        confidence=extraction.confidence,
        stage=flow.stage.value,
    )


def _log_final(
    flow: JudgeLineFlow,
    caller_hash: str,
    *,
    end_reason: str,
    final_status: str | None = None,
    summary_text: str | None = None,
) -> None:
    if final_status is None:
        final_status = flow.call_result.status.value if flow.call_result else "no_result"
    if summary_text is None:
        summary_text = flow.spoken_summary
    _log_judge_event(
        "final_result",
        caller_hash,
        final_status=final_status,
        summary_text=summary_text,
        summary_played=flow.stage
        in (JudgeStage.AWAIT_FAREWELL_PLAYBACK, JudgeStage.ENDED),
        end_reason=end_reason,
        stage=flow.stage.value,
    )


async def _run_judge_mode(
    ctx: Any,
    config: JudgeLineConfig,
    caller_number: str,
) -> None:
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
        silence_timeout_sec=config.silence_timeout_sec,
    )
    flow = JudgeLineFlow(caller_number=caller_number, config=config, guard=guard)
    opening = flow.start()
    if not flow.authorized:
        _log_stage(flow, caller_hash, "init")
        _log_judge_event("guard_denied", caller_hash, reason=flow.blocked_reason)
        voice = LiveVoiceCall(ctx, config, tts_only=True)
        await voice.start()
        try:
            await voice.say(opening.text)
            decision = flow.on_blocked_playback_completed()
            await asyncio.sleep(decision.wait_sec)
            _log_stage(flow, caller_hash, "blocked")
            _log_final(
                flow,
                caller_hash,
                end_reason="guard_denied",
                final_status="blocked",
                summary_text=opening.text,
            )
        finally:
            await voice.close()
            await voice.delete_room()
        return
    voice = LiveVoiceCall(ctx, config)
    await voice.start()
    final_logged = False
    try:
        _log_stage(flow, caller_hash, "init")
        await voice.say(opening.text)
        loop = asyncio.get_running_loop()
        menu_deadline = loop.time() + float(config.language_menu_timeout_sec)
        digit: str | None = None
        while loop.time() < menu_deadline:
            event = await voice.wait_event(menu_deadline - loop.time())
            if event is None:
                break
            if event[0] == "dtmf":
                digit = event[1]
                break
        before_stage = flow.stage.value
        prompt = flow.choose_language(digit)
        _log_stage(flow, caller_hash, before_stage, lang=flow.lang, digit=digit)
        await voice.say(prompt.text)
        last_activity = loop.time()

        while flow.remaining_seconds() > 0:
            event = await voice.wait_event(min(flow.remaining_seconds(), 1.0))
            if event is None:
                if voice.closed.is_set():
                    _log_final(
                        flow,
                        caller_hash,
                        end_reason="participant_disconnected",
                    )
                    final_logged = True
                    break
                if loop.time() - last_activity >= float(config.silence_timeout_sec):
                    gate = EtiquetteGate(lang=flow.lang)
                    farewell_text = flow.script.farewell
                    await voice.say(farewell_text)
                    gate.record_agent_turn(farewell_text, playback_completed=True)
                    decision = gate.can_end_call()
                    if decision.allowed:
                        await asyncio.sleep(decision.wait_sec)
                    flow.end_reason = "silence_timeout"
                    _log_final(
                        flow,
                        caller_hash,
                        end_reason="silence_timeout",
                    )
                    final_logged = True
                    break
                continue
            last_activity = loop.time()
            kind, text = event
            if kind != "transcript":
                continue
            before_stage = flow.stage.value
            update = flow.handle_callee_text(text)
            _log_extraction(flow, caller_hash, update)
            if flow.stage.value != before_stage:
                _log_stage(flow, caller_hash, before_stage)
            if update.suppress_speech or update.waiting:
                continue
            if update.reprompt and update.prompt is not None:
                _log_stage(
                    flow,
                    caller_hash,
                    before_stage,
                    judge_event="reprompt",
                    prompt_kind=update.prompt.kind,
                )
                await voice.say(update.prompt.text)
                last_activity = loop.time()
                continue
            if update.resumed and update.prompt is not None:
                await voice.say(update.prompt.text)
                last_activity = loop.time()
                continue
            if update.prompt is None:
                continue
            if update.prompt.kind == "summary":
                await voice.say(update.prompt.text)
                before_stage = flow.stage.value
                farewell = flow.on_summary_playback_completed()
                _log_stage(flow, caller_hash, before_stage)
                await voice.say(farewell.text)
                before_stage = flow.stage.value
                decision = flow.on_farewell_playback_completed()
                _log_stage(flow, caller_hash, before_stage)
                await asyncio.sleep(decision.wait_sec)
                _log_final(
                    flow,
                    caller_hash,
                    end_reason=flow.end_reason or "completed",
                )
                final_logged = True
                break
            await voice.say(update.prompt.text)
            last_activity = loop.time()
        if not final_logged:
            reason = (
                "max_duration_timeout"
                if flow.remaining_seconds() <= 0
                else "voice_closed"
            )
            _log_final(flow, caller_hash, end_reason=reason)
            final_logged = True
        await voice.close()
        await voice.delete_room()
    except asyncio.CancelledError:
        _log_final(flow, caller_hash, end_reason="cancelled")
        await voice.close()
        raise
    except Exception:
        _log_final(flow, caller_hash, end_reason="error")
        await voice.close()
        raise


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
