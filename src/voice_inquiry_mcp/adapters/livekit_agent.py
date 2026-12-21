"""Optional LiveKit Cloud realtime voice worker for voice-inquiry-mcp.

This module wraps the core deterministic guards (`EtiquetteGate`, `HoldDetector`,
`WhisperManager`, `IvrNavigator`, `PreDialGuard`, and the shared stock gate) behind a
LiveKit Cloud worker using an explicit `agent_name="voice-inquiry-mcp"` so it never
collides with other agents sharing the same LiveKit project.

The module is safe to import without `livekit-agents` or `livekit-plugins-openai`
installed; those packages are imported lazily only when starting the worker.
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import math
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from voice_inquiry_mcp.etiquette import EtiquetteGate, HangupDecision
from voice_inquiry_mcp.classifier import (
    ClassifierHold,
    ClassifierOutput,
    ClassifierStock,
    StockAnswerClassifier,
)
from voice_inquiry_mcp.extractor import (
    ExtractionOutput,
    extraction_from_gate_outcome,
    render_sms_receipt,
)
from voice_inquiry_mcp.hold_detector import HoldDetector, HoldTransition
from voice_inquiry_mcp.ivr import IvrDecision, IvrNavigator
from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.judge_realtime import evaluate_stock_gate
from voice_inquiry_mcp.models import (
    CallResult,
    EtiquetteState,
    IvrMode,
    SafetyCheckResult,
    TranscriptTurn,
    WhisperItem,
)
from voice_inquiry_mcp.personas import load_persona
from voice_inquiry_mcp.safety import DEFAULT_MAX_DURATION_SEC, PreDialGuard
from voice_inquiry_mcp.whisper import WhisperManager

DEFAULT_AGENT_NAME = "voice-inquiry-mcp"
ROOM_PREFIX = "inquiry-session-"
_SAFE_SESSION_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_DTMF_CODES: dict[str, int] = {
    **{str(i): i for i in range(10)},
    "*": 10,
    "#": 11,
}
_IVR_PROMPT_RE = re.compile(
    r"(?:\bpress\s+[0-9*#]\b|\bfor\s+\w+[,\s]+press\b|눌러주세요|번호를\s*누르|押してください|番を押)",
    re.IGNORECASE,
)


def dtmf_code_for_digit(digit: str) -> int:
    """Convert a DTMF character in `[0-9*#]` to its RFC 4733 event code."""
    clean = str(digit).strip()
    if clean not in _DTMF_CODES:
        raise ValueError(
            f"Invalid DTMF digit '{digit}': must be a single character in [0-9*#]."
        )
    return _DTMF_CODES[clean]


def _safe_timestamp_ms(value: Any) -> int:
    """Parse a non-negative integer millisecond timestamp defensively."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, str) and not value.strip():
        return 0
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(numeric) or numeric < 0:
        return 0
    return int(numeric)


def _looks_like_ivr_prompt(text: str) -> bool:
    return bool(_IVR_PROMPT_RE.search(text or ""))


def room_name_for_session(session_id: str) -> str:
    """Return a deterministic, LiveKit-safe room name `inquiry-session-{id}`."""
    cleaned = _SAFE_SESSION_RE.sub("-", (session_id or "").strip()).strip("-")
    if not cleaned:
        raise ValueError("session_id must contain at least one alphanumeric character.")
    return f"{ROOM_PREFIX}{cleaned}"


@dataclass(frozen=True)
class LiveKitAgentConfig:
    """Environment-driven configuration for the LiveKit Cloud voice worker."""

    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    openai_api_key: str = ""
    sip_outbound_trunk_id: str = ""
    agent_name: str = DEFAULT_AGENT_NAME
    default_lang: str = "en-US"
    max_duration_sec: int = DEFAULT_MAX_DURATION_SEC
    dry_run: bool = True
    allowlist: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_env(cls) -> "LiveKitAgentConfig":
        raw_dry = os.getenv("VOICE_INQUIRY_DRY_RUN", "true").strip().lower()
        raw_allow = os.getenv("VOICE_INQUIRY_ALLOWLIST", "")
        allowlist = tuple(item.strip() for item in raw_allow.split(",") if item.strip())
        try:
            max_dur = int(os.getenv("VOICE_INQUIRY_MAX_DURATION_SEC", str(DEFAULT_MAX_DURATION_SEC)))
        except ValueError:
            max_dur = DEFAULT_MAX_DURATION_SEC
        return cls(
            livekit_url=os.getenv("LIVEKIT_URL", "").strip(),
            livekit_api_key=os.getenv("LIVEKIT_API_KEY", "").strip(),
            livekit_api_secret=os.getenv("LIVEKIT_API_SECRET", "").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            sip_outbound_trunk_id=os.getenv("LIVEKIT_SIP_OUTBOUND_TRUNK_ID", "").strip(),
            agent_name=os.getenv("LIVEKIT_AGENT_NAME", DEFAULT_AGENT_NAME).strip()
            or DEFAULT_AGENT_NAME,
            default_lang=os.getenv("VOICE_INQUIRY_DEFAULT_LANG", "en-US").strip() or "en-US",
            max_duration_sec=min(max_dur, DEFAULT_MAX_DURATION_SEC),
            dry_run=raw_dry not in ("0", "false", "no"),
            allowlist=allowlist,
        )

    @property
    def is_livekit_configured(self) -> bool:
        return all([self.livekit_url, self.livekit_api_key, self.livekit_api_secret])

    @property
    def is_ready_for_live_call(self) -> bool:
        return bool(
            not self.dry_run
            and self.is_livekit_configured
            and self.openai_api_key
            and self.sip_outbound_trunk_id
        )


def _has_module(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def check_live_readiness(config: LiveKitAgentConfig | None = None) -> dict[str, Any]:
    """Verify required env vars and optional SDK availability without exposing secrets."""
    cfg = config or LiveKitAgentConfig.from_env()
    env_present = {
        "LIVEKIT_URL": bool(cfg.livekit_url),
        "LIVEKIT_API_KEY": bool(cfg.livekit_api_key),
        "LIVEKIT_API_SECRET": bool(cfg.livekit_api_secret),
        "OPENAI_API_KEY": bool(cfg.openai_api_key),
        "LIVEKIT_SIP_OUTBOUND_TRUNK_ID": bool(cfg.sip_outbound_trunk_id),
    }
    missing_env = [name for name, present in env_present.items() if not present]
    sdks = {
        "livekit_agents": _has_module("livekit.agents"),
        "livekit_plugins_openai": _has_module("livekit.plugins.openai"),
    }
    missing_sdks = [name for name, available in sdks.items() if not available]
    return {
        "ready_for_live_call": bool(not cfg.dry_run and not missing_env and not missing_sdks),
        "dry_run": cfg.dry_run,
        "agent_name": cfg.agent_name,
        "env_present": env_present,
        "missing_env": missing_env,
        "sdks": sdks,
        "missing_sdks": missing_sdks,
    }


@dataclass(frozen=True)
class InquiryJobPayload:
    """Metadata payload passed to a LiveKit agent dispatch job."""

    session_id: str
    target_number: str
    target_name: str = ""
    item: str = ""
    lang: str = "en-US"
    caller_lang: str = "en-US"
    persona: str = "personal"
    origin_country: str | None = None
    ivr_mode: IvrMode = IvrMode.AUTO
    preset_digits: tuple[str, ...] = field(default_factory=tuple)
    dry_run: bool = True

    @property
    def room_name(self) -> str:
        return room_name_for_session(self.session_id)

    @classmethod
    def from_json(cls, raw: str | dict[str, Any] | None) -> "InquiryJobPayload":
        if raw is None or raw == "":
            raise ValueError("Job metadata payload is required.")
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid job metadata JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("Job metadata payload must be a JSON object.")
        session_id = str(data.get("session_id", "")).strip()
        target_number = str(data.get("target_number", "")).strip()
        if not session_id:
            raise ValueError("Job metadata requires 'session_id'.")
        if not target_number:
            raise ValueError("Job metadata requires 'target_number'.")
        raw_mode = str(data.get("ivr_mode", IvrMode.AUTO.value)).strip().lower()
        ivr_mode = IvrMode(raw_mode) if raw_mode in {m.value for m in IvrMode} else IvrMode.AUTO
        raw_digits = data.get("preset_digits", [])
        preset_digits = (
            tuple(str(d) for d in raw_digits)
            if isinstance(raw_digits, (list, tuple))
            else ()
        )
        return cls(
            session_id=session_id,
            target_number=target_number,
            target_name=str(data.get("target_name", "")).strip(),
            item=str(data.get("item", "")).strip(),
            lang=str(data.get("lang", "en-US")).strip() or "en-US",
            caller_lang=str(data.get("caller_lang", "en-US")).strip() or "en-US",
            persona=str(data.get("persona", "personal")).strip() or "personal",
            origin_country=str(data["origin_country"]).strip().upper()
            if data.get("origin_country")
            else None,
            ivr_mode=ivr_mode,
            preset_digits=preset_digits,
            dry_run=bool(data.get("dry_run", True)),
        )


class InquirySessionRuntime:
    """Framework-agnostic session controller wired into the LiveKit worker.

    Centralizes every safety and etiquette invariant so both offline unit tests
    and live LiveKit Cloud sessions execute the exact same guard logic.
    """

    def __init__(
        self,
        payload: InquiryJobPayload,
        config: LiveKitAgentConfig | None = None,
        guard: PreDialGuard | None = None,
        classifier: StockAnswerClassifier | None = None,
    ) -> None:
        self.payload = payload
        self.config = config or LiveKitAgentConfig.from_env()
        self.guard = guard or PreDialGuard(
            allowlist=list(self.config.allowlist),
            max_duration_sec=self.config.max_duration_sec,
        )
        self.etiquette = EtiquetteGate(lang=payload.lang)
        self.hold_detector = HoldDetector()
        self.whisper = WhisperManager()
        self.persona = load_persona(payload.persona, allow_custom_paths=False)
        self.ivr = IvrNavigator(
            mode=payload.ivr_mode,
            preset_digits=list(payload.preset_digits),
        )
        self.classifier = classifier or StockAnswerClassifier()
        self.transcript: list[TranscriptTurn] = []
        self.confidentiality_hits: list[str] = []
        self.last_safety_check: SafetyCheckResult | None = None

    @property
    def call_id(self) -> str:
        return self.payload.session_id

    @property
    def room_name(self) -> str:
        return self.payload.room_name

    def check_pre_dial(self, *, consume_quota: bool = False) -> SafetyCheckResult:
        """Run `PreDialGuard` honoring the stricter of config/payload dry_run flags."""
        effective_dry_run = self.config.dry_run or self.payload.dry_run
        result = self.guard.check(
            self.payload.target_number,
            origin_country=self.payload.origin_country,
            dry_run=effective_dry_run,
            consume_quota=consume_quota,
        )
        self.last_safety_check = result
        return result

    def handle_incoming_audio_text(
        self,
        text: str,
        *,
        is_music: bool = False,
        speaker: str = "callee",
        timestamp_ms: int = 0,
    ) -> tuple[HoldTransition, IvrDecision | None]:
        """Feed incoming ASR/transcript text through HoldDetector and IvrNavigator."""
        ts_ms = _safe_timestamp_ms(timestamp_ms)
        hold_tx = self.hold_detector.observe(text, is_music=is_music, timestamp_ms=ts_ms)
        if text.strip():
            turn_speaker = "ivr" if speaker == "ivr" else "callee"
            self.transcript.append(
                TranscriptTurn(
                    speaker=turn_speaker,
                    text=text.strip(),
                    lang=self.payload.lang,
                    timestamp_ms=ts_ms,
                )
            )
        ivr_decision: IvrDecision | None = None
        if speaker == "ivr" and not is_music:
            ivr_decision = self.ivr.next_step(text, timestamp_ms=ts_ms)
        return hold_tx, ivr_decision

    def queue_whisper(self, instruction: str, *, timestamp_ms: int = 0) -> WhisperItem:
        return self.whisper.queue(
            self.call_id,
            instruction,
            timestamp_ms=_safe_timestamp_ms(timestamp_ms),
        )

    def prepare_agent_turn(self, draft_utterance: str, *, timestamp_ms: int = 0) -> tuple[str, str]:
        """Inject pending whispers as a private system note and sanitize outbound speech."""
        ts_ms = _safe_timestamp_ms(timestamp_ms)
        injected = self.whisper.inject_pending(self.call_id, timestamp_ms=ts_ms)
        note = self.whisper.build_private_system_note(injected)
        sanitized = self.whisper.sanitize_agent_utterance(draft_utterance, injected)
        sanitized, blocked = self.persona.redact_blocked_phrases(sanitized)
        if blocked:
            self.confidentiality_hits.extend(blocked)
        if injected:
            self.whisper.consume_injected(self.call_id, timestamp_ms=ts_ms)
        return note, sanitized

    def record_agent_utterance(
        self,
        text: str,
        *,
        playback_completed: bool = False,
        timestamp_ms: int = 0,
    ) -> None:
        safe_text, blocked = self.persona.redact_blocked_phrases(text)
        if blocked:
            self.confidentiality_hits.extend(blocked)
        self.etiquette.record_agent_turn(safe_text, playback_completed=playback_completed)
        self.transcript.append(
            TranscriptTurn(
                speaker="agent",
                text=safe_text,
                lang=self.payload.lang,
                timestamp_ms=_safe_timestamp_ms(timestamp_ms),
                playback_completed=playback_completed,
            )
        )

    def request_hangup(
        self,
        *,
        last_agent_turn: str | None = None,
        playback_completed: bool | None = None,
        remote_hangup: bool | None = None,
    ) -> HangupDecision:
        return self.etiquette.can_end_call(
            last_agent_turn=last_agent_turn,
            playback_completed=playback_completed,
            remote_hangup=remote_hangup,
        )

    async def classify_transcript(self) -> ClassifierOutput:
        """Run the independent classifier over the outbound inquiry transcript."""
        if not self.transcript:
            return ClassifierOutput(
                stock=ClassifierStock.UNCERTAIN,
                hold=ClassifierHold.NOT_ASKED,
                evidence_quote="",
                reason="no_answer_turns",
            )
        classifier = getattr(self, "classifier", None) or StockAnswerClassifier()
        return await classifier.classify(
            self.transcript,
            item=self.payload.item or "Trail Shoes",
            language=self.payload.lang,
        )

    async def finalize_result_async(
        self,
        *,
        sip_status: int | None = 200,
        duration_sec: float = 0.0,
    ) -> CallResult:
        """Classify the transcript, then apply the shared gate for the outbound result."""
        classifier_output = await self.classify_transcript()
        return self.finalize_result(
            sip_status=sip_status,
            duration_sec=duration_sec,
            classifier=classifier_output,
        )

    def finalize_result(
        self,
        *,
        sip_status: int | None = 200,
        duration_sec: float = 0.0,
        classifier: ClassifierOutput | None = None,
    ) -> CallResult:
        """Produce the final evidence-backed `CallResult` and SMS Proof Receipt."""
        effective_dry_run = self.config.dry_run or self.payload.dry_run
        if sip_status is not None and sip_status != 200:
            extraction = ExtractionOutput(
                status=InquiryStatus.UNCERTAIN,
                confidence=0.1,
                evidence_quote=None,
                translated_quote=None,
                follow_up_needed=True,
            )
        else:
            gate_outcome = evaluate_stock_gate(
                self.transcript,
                classifier=classifier,
                tool_status=None,
                config=JudgeLineConfig(
                    live_mode=not effective_dry_run,
                    item=self.payload.item or "Trail Shoes",
                    store_name=self.payload.target_name or "Demo Store",
                ),
                caller_lang=self.payload.caller_lang,
                allow_reask=False,
                allow_hold_question=False,
            )
            extraction = extraction_from_gate_outcome(
                gate_outcome,
                self.transcript,
                caller_lang=self.payload.caller_lang,
            )
        receipt = render_sms_receipt(
            target_name=self.payload.target_name,
            target_number=self.payload.target_number,
            item=self.payload.item,
            status=extraction.status,
            confidence=extraction.confidence,
            evidence_quote=extraction.evidence_quote,
            etiquette_verified=self.etiquette.verified,
            ivr_path=self.ivr.path,
            sip_diagnostic=self.last_safety_check.diagnostic if self.last_safety_check else None,
            dry_run=effective_dry_run,
        )
        return CallResult(
            call_id=self.call_id,
            target_name=self.payload.target_name,
            target_number=self.payload.target_number,
            lang=self.payload.lang,
            item=self.payload.item,
            persona=self.persona.id,
            dry_run=effective_dry_run,
            status=extraction.status,
            confidence=extraction.confidence,
            evidence_quote=extraction.evidence_quote,
            translated_quote=extraction.translated_quote,
            follow_up_needed=extraction.follow_up_needed,
            ivr_path=list(self.ivr.path),
            etiquette_verified=self.etiquette.verified,
            etiquette_state=self.etiquette.state,
            hold_events=list(self.hold_detector.events),
            whisper_queue=self.whisper.get_queue(self.call_id),
            sip_status=sip_status,
            sip_diagnostic=self.last_safety_check.diagnostic if self.last_safety_check else None,
            sms_receipt=receipt,
            transcript=list(self.transcript),
            duration_sec=duration_sec,
            max_duration_sec=self.config.max_duration_sec,
        )


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


class LiveKitMediaBridge:
    """Testable LiveKit media/DTMF/RPC bridge wrapping `InquirySessionRuntime`.

    Binds LiveKit room events (`data_received`, `participant_disconnected`,
    `disconnected`), RFC 4733 `publish_dtmf`, speech/transcript callbacks,
    playback-completion gating, and hard 180s duration shutdown without
    requiring `livekit-agents` to be installed for unit tests.
    """

    def __init__(
        self,
        runtime: InquirySessionRuntime,
        room: Any = None,
        *,
        speak_fn: Callable[[str], Awaitable[None]] | None = None,
        delete_room_fn: Callable[[], Awaitable[None]] | None = None,
        disconnect_fn: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.runtime = runtime
        self.room = room
        self.speak_fn = speak_fn
        self.delete_room_fn = delete_room_fn
        self.disconnect_fn = disconnect_fn
        self.done_event = asyncio.Event()
        self.cancelled = False
        self.disconnected = False
        self.disconnect_reason: str | None = None
        self.published_dtmf: list[tuple[int, str]] = []
        self.published_events: list[dict[str, Any]] = []
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def publish_event(self, payload: dict[str, Any]) -> None:
        """Publish a reliable JSON event over LiveKit data channel when available."""
        self.published_events.append(payload)
        lp = getattr(self.room, "local_participant", None) if self.room is not None else None
        if lp is not None and callable(getattr(lp, "publish_data", None)):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            await _maybe_await(lp.publish_data(raw, reliable=True))

    async def publish_dtmf(self, digit: str, *, reason: str = "IVR navigation") -> int:
        """Send an RFC 4733 DTMF tone via `local_participant.publish_dtmf`."""
        clean_digit = str(digit).strip()
        code = dtmf_code_for_digit(clean_digit)
        self.published_dtmf.append((code, clean_digit))
        lp = getattr(self.room, "local_participant", None) if self.room is not None else None
        if lp is not None and callable(getattr(lp, "publish_dtmf", None)):
            await _maybe_await(lp.publish_dtmf(code=code, digit=clean_digit))
        await self.publish_event(
            {
                "type": "dtmf_sent",
                "call_id": self.runtime.call_id,
                "digit": clean_digit,
                "code": code,
                "reason": reason,
            }
        )
        return code

    async def handle_data_packet(self, raw: bytes | str | dict[str, Any]) -> dict[str, Any]:
        """Handle live control packets (`whisper_to_call`, `send_dtmf`, `cancel_call`)."""
        try:
            if isinstance(raw, bytes):
                data = json.loads(raw.decode("utf-8"))
            elif isinstance(raw, str):
                data = json.loads(raw)
            elif isinstance(raw, dict):
                data = dict(raw)
            else:
                return {"ok": False, "error": "Unsupported data packet type."}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": f"Invalid JSON control packet: {exc}"}

        if not isinstance(data, dict):
            return {"ok": False, "error": "Control packet must be a JSON object."}

        action = str(data.get("type") or data.get("action") or "").strip().lower()
        timestamp_ms = _safe_timestamp_ms(data.get("timestamp_ms", 0))

        if action in ("whisper_to_call", "whisper"):
            instruction = str(data.get("instruction", "")).strip()
            if not instruction:
                return {"ok": False, "error": "Missing whisper instruction."}
            item = self.runtime.queue_whisper(instruction, timestamp_ms=timestamp_ms)
            ack = {
                "type": "whisper_ack",
                "ok": True,
                "call_id": self.runtime.call_id,
                "whisper_id": item.id,
                "status": item.status.value,
            }
            await self.publish_event(ack)
            return ack

        if action == "send_dtmf":
            digit = str(data.get("digit", "")).strip()
            reason = str(data.get("reason", "Manual send_dtmf")).strip() or "Manual send_dtmf"
            try:
                code = dtmf_code_for_digit(digit)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            step = self.runtime.ivr.record_manual_digit(
                digit, reason=reason, timestamp_ms=timestamp_ms
            )
            await self.publish_dtmf(digit, reason=reason)
            return {
                "type": "dtmf_ack",
                "ok": True,
                "call_id": self.runtime.call_id,
                "digit": step.digit_sent,
                "code": code,
            }

        if action in ("cancel_call", "cancel"):
            self.cancelled = True
            decision = await self.gated_disconnect(
                reason="cancelled_by_operator",
                force_after_grace=True,
            )
            return {
                "type": "cancel_ack",
                "ok": True,
                "call_id": self.runtime.call_id,
                "cancelled": True,
                "disconnected": self.disconnected,
                "etiquette_state": decision.state.value,
            }

        return {"ok": False, "error": f"Unknown control action: {action!r}"}

    async def handle_user_speech(
        self,
        text: str,
        *,
        is_music: bool = False,
        speaker: str | None = None,
        timestamp_ms: int = 0,
    ) -> tuple[HoldTransition, IvrDecision | None]:
        """Route `user_speech_committed` / ASR text to HoldDetector and IvrNavigator."""
        effective_speaker = speaker
        if effective_speaker is None:
            effective_speaker = "ivr" if (is_music or _looks_like_ivr_prompt(text)) else "callee"
        hold_tx, ivr_decision = self.runtime.handle_incoming_audio_text(
            text,
            is_music=is_music,
            speaker=effective_speaker,
            timestamp_ms=timestamp_ms,
        )
        if ivr_decision is not None and ivr_decision.digit:
            await self.publish_dtmf(ivr_decision.digit, reason=ivr_decision.reason)
        if text.strip():
            await self.publish_event(
                {
                    "type": "transcript_turn",
                    "call_id": self.runtime.call_id,
                    "speaker": "ivr" if effective_speaker == "ivr" else "callee",
                    "text": text.strip(),
                    "timestamp_ms": timestamp_ms,
                    "hold_state": hold_tx.state.value,
                }
            )
        return hold_tx, ivr_decision

    async def handle_agent_speech_completed(self) -> EtiquetteState:
        """Mark latest agent speech playback completed on `EtiquetteGate`."""
        state = self.runtime.etiquette.mark_playback_completed()
        for turn in reversed(self.runtime.transcript):
            if turn.speaker == "agent":
                turn.playback_completed = True
                break
        await self.publish_event(
            {
                "type": "agent_speech_completed",
                "call_id": self.runtime.call_id,
                "etiquette_state": state.value,
                "etiquette_verified": self.runtime.etiquette.verified,
            }
        )
        return state

    async def handle_remote_hangup(self) -> HangupDecision:
        """Bypass farewell wait when the remote party disconnects first."""
        self.runtime.etiquette.mark_remote_hangup()
        return await self.gated_disconnect(reason="remote_hangup", remote_hangup=True)

    async def _perform_disconnect(self) -> None:
        if self.delete_room_fn is not None:
            await _maybe_await(self.delete_room_fn())
        elif self.room is not None and callable(getattr(self.room, "delete_room", None)):
            await _maybe_await(self.room.delete_room())
        elif self.disconnect_fn is not None:
            await _maybe_await(self.disconnect_fn())
        elif self.room is not None and callable(getattr(self.room, "disconnect", None)):
            await _maybe_await(self.room.disconnect())
        self.disconnected = True
        self.done_event.set()

    async def gated_disconnect(
        self,
        *,
        reason: str = "completed",
        farewell_text: str | None = None,
        remote_hangup: bool = False,
        force_after_grace: bool = False,
    ) -> HangupDecision:
        """Enforce `EtiquetteGate` before deleting/disconnecting the LiveKit room."""
        if self.disconnected:
            return self.runtime.request_hangup()

        if remote_hangup:
            decision = self.runtime.request_hangup(remote_hangup=True)
            result = await self.runtime.finalize_result_async(sip_status=200)
            await self.publish_event({"type": "call_result", "result": result.model_dump(mode="json")})
            self.disconnect_reason = reason
            await self._perform_disconnect()
            return decision

        decision = self.runtime.request_hangup()
        if not decision.allowed and decision.state == EtiquetteState.IDLE and self.speak_fn is not None:
            farewell = farewell_text or self.runtime.etiquette.policy.default_farewell
            self.runtime.record_agent_utterance(farewell, playback_completed=False)
            await _maybe_await(self.speak_fn(farewell))
            decision = self.runtime.request_hangup()

        if not decision.allowed and not force_after_grace:
            return decision

        if decision.allowed and decision.wait_sec > 0:
            await asyncio.sleep(decision.wait_sec)

        result = await self.runtime.finalize_result_async(sip_status=200)
        await self.publish_event({"type": "call_result", "result": result.model_dump(mode="json")})
        self.disconnect_reason = reason
        await self._perform_disconnect()
        return decision

    def attach_room_listeners(self) -> None:
        """Attach event and RPC handlers to a LiveKit `Room` if methods are present."""
        if self.room is None:
            return
        on = getattr(self.room, "on", None)
        if callable(on):
            def _on_data_received(packet: Any, *args: Any, **kwargs: Any) -> None:
                raw = getattr(packet, "data", packet)
                self._spawn(self.handle_data_packet(raw))

            def _on_participant_disconnected(*args: Any, **kwargs: Any) -> None:
                self._spawn(self.handle_remote_hangup())

            def _on_disconnected(*args: Any, **kwargs: Any) -> None:
                self.disconnected = True
                self.done_event.set()

            on("data_received", _on_data_received)
            on("participant_disconnected", _on_participant_disconnected)
            on("disconnected", _on_disconnected)

        lp = getattr(self.room, "local_participant", None)
        register_rpc = getattr(lp, "register_rpc_method", None) if lp is not None else None
        if callable(register_rpc):
            for method_name in ("whisper_to_call", "send_dtmf", "cancel_call"):
                def _make_handler(name: str) -> Callable[[Any], Awaitable[str]]:
                    async def _rpc_handler(rpc_data: Any) -> str:
                        raw_payload = getattr(rpc_data, "payload", "{}") or "{}"
                        try:
                            if isinstance(raw_payload, bytes):
                                parsed = json.loads(raw_payload.decode("utf-8"))
                            elif isinstance(raw_payload, str):
                                parsed = json.loads(raw_payload)
                            elif isinstance(raw_payload, dict):
                                parsed = dict(raw_payload)
                            else:
                                return json.dumps(
                                    {"ok": False, "error": "Unsupported RPC payload type."}
                                )
                        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                            return json.dumps(
                                {"ok": False, "error": f"Invalid RPC JSON payload: {exc}"}
                            )
                        if not isinstance(parsed, dict):
                            return json.dumps(
                                {"ok": False, "error": "RPC payload must be a JSON object."}
                            )
                        parsed.setdefault("type", name)
                        resp = await self.handle_data_packet(parsed)
                        return json.dumps(resp, ensure_ascii=False)

                    return _rpc_handler

                register_rpc(method_name, _make_handler(method_name))

    async def run_with_duration_cap(self, *, max_duration_sec: float | None = None) -> HangupDecision:
        """Wait until call completes or hard 180s cap triggers gated shutdown."""
        cap = min(
            float(self.runtime.config.max_duration_sec if max_duration_sec is None else max_duration_sec),
            float(DEFAULT_MAX_DURATION_SEC),
        )
        try:
            await asyncio.wait_for(self.done_event.wait(), timeout=cap)
        except TimeoutError:
            return await self.gated_disconnect(
                reason="max_duration_timeout",
                force_after_grace=True,
            )
        return self.runtime.request_hangup()


def _require_livekit_agents() -> Any:
    """Import `livekit.agents` lazily with an actionable installation message."""
    try:
        from livekit import agents  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Optional dependency 'livekit-agents' is not installed. "
            "Install with: pip install 'voice-inquiry-mcp[livekit]'"
        ) from exc
    return agents


async def entrypoint(ctx: Any) -> None:
    """LiveKit Cloud worker entrypoint for `agent_name='voice-inquiry-mcp'`."""
    from voice_inquiry_mcp.judge_line import judge_live_mode_enabled

    if judge_live_mode_enabled():
        from voice_inquiry_mcp.judge_voice import live_entrypoint

        await live_entrypoint(ctx, role="inquiry")
        return

    config = LiveKitAgentConfig.from_env()
    payload = InquiryJobPayload.from_json(getattr(ctx.job, "metadata", "") or "")
    runtime = InquirySessionRuntime(payload=payload, config=config)

    dry_run = runtime.config.dry_run or payload.dry_run
    safety = runtime.check_pre_dial(consume_quota=not dry_run)
    if not safety.allowed:
        raise PermissionError(
            f"PreDialGuard blocked call ({safety.rule_triggered}): {safety.reason}"
        )

    await ctx.connect()

    if dry_run:
        # In dry-run mode we never dial a real SIP trunk; finalize immediately.
        result = await runtime.finalize_result_async(sip_status=200)
        await ctx.room.local_participant.publish_data(
            result.model_dump_json().encode("utf-8"),
            reliable=True,
        )
        return

    if not config.is_ready_for_live_call:
        raise RuntimeError(
            "Live mode requires LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, "
            "OPENAI_API_KEY, and LIVEKIT_SIP_OUTBOUND_TRUNK_ID."
        )

    bridge = LiveKitMediaBridge(runtime=runtime, room=ctx.room)
    bridge.attach_room_listeners()
    await bridge.run_with_duration_cap(max_duration_sec=config.max_duration_sec)


def build_worker_options(config: LiveKitAgentConfig | None = None) -> Any:
    """Build LiveKit `WorkerOptions` pinned to `agent_name='voice-inquiry-mcp'`."""
    from voice_inquiry_mcp.judge_voice import prewarm_judge_worker

    cfg = config or LiveKitAgentConfig.from_env()
    agents = _require_livekit_agents()
    return agents.WorkerOptions(
        entrypoint_fnc=entrypoint,
        agent_name=cfg.agent_name,
        prewarm_fnc=prewarm_judge_worker,
        num_idle_processes=1,
    )


def main() -> None:
    """CLI entrypoint for launching the LiveKit Cloud worker."""
    agents = _require_livekit_agents()
    agents.cli.run_app(build_worker_options())


if __name__ == "__main__":
    main()
