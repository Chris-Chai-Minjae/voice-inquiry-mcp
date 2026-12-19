"""Optional LiveKit Cloud realtime voice worker for voice-inquiry-mcp.

This module wraps the core deterministic guards (`EtiquetteGate`, `HoldDetector`,
`WhisperManager`, `IvrNavigator`, `PreDialGuard`, and `extract_evidence`) behind a
LiveKit Cloud worker using an explicit `agent_name="voice-inquiry-mcp"` so it never
collides with other agents sharing the same LiveKit project.

The module is safe to import without `livekit-agents` or `livekit-plugins-openai`
installed; those packages are imported lazily only when starting the worker.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from voice_inquiry_mcp.etiquette import EtiquetteGate, HangupDecision
from voice_inquiry_mcp.extractor import ExtractionOutput, extract_evidence, render_sms_receipt
from voice_inquiry_mcp.hold_detector import HoldDetector, HoldTransition
from voice_inquiry_mcp.ivr import IvrDecision, IvrNavigator
from voice_inquiry_mcp.models import (
    CallResult,
    IvrMode,
    SafetyCheckResult,
    TranscriptTurn,
    WhisperItem,
)
from voice_inquiry_mcp.safety import DEFAULT_MAX_DURATION_SEC, PreDialGuard
from voice_inquiry_mcp.whisper import WhisperManager

DEFAULT_AGENT_NAME = "voice-inquiry-mcp"
ROOM_PREFIX = "inquiry-session-"
_SAFE_SESSION_RE = re.compile(r"[^a-zA-Z0-9_-]+")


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


@dataclass(frozen=True)
class InquiryJobPayload:
    """Metadata payload passed to a LiveKit agent dispatch job."""

    session_id: str
    target_number: str
    target_name: str = ""
    item: str = ""
    lang: str = "en-US"
    caller_lang: str = "en-US"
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
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        session_id = str(data.get("session_id", "")).strip()
        target_number = str(data.get("target_number", "")).strip()
        if not session_id:
            raise ValueError("Job metadata requires 'session_id'.")
        if not target_number:
            raise ValueError("Job metadata requires 'target_number'.")
        raw_mode = str(data.get("ivr_mode", IvrMode.AUTO.value)).strip().lower()
        ivr_mode = IvrMode(raw_mode) if raw_mode in {m.value for m in IvrMode} else IvrMode.AUTO
        return cls(
            session_id=session_id,
            target_number=target_number,
            target_name=str(data.get("target_name", "")).strip(),
            item=str(data.get("item", "")).strip(),
            lang=str(data.get("lang", "en-US")).strip() or "en-US",
            caller_lang=str(data.get("caller_lang", "en-US")).strip() or "en-US",
            origin_country=str(data["origin_country"]).strip().upper()
            if data.get("origin_country")
            else None,
            ivr_mode=ivr_mode,
            preset_digits=tuple(str(d) for d in data.get("preset_digits", [])),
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
        self.ivr = IvrNavigator(
            mode=payload.ivr_mode,
            preset_digits=list(payload.preset_digits),
        )
        self.transcript: list[TranscriptTurn] = []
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
        hold_tx = self.hold_detector.observe(text, is_music=is_music, timestamp_ms=timestamp_ms)
        if text.strip():
            turn_speaker = "ivr" if speaker == "ivr" else "callee"
            self.transcript.append(
                TranscriptTurn(
                    speaker=turn_speaker,
                    text=text.strip(),
                    lang=self.payload.lang,
                    timestamp_ms=timestamp_ms,
                )
            )
        ivr_decision: IvrDecision | None = None
        if speaker == "ivr" and not is_music:
            ivr_decision = self.ivr.next_step(text, timestamp_ms=timestamp_ms)
        return hold_tx, ivr_decision

    def queue_whisper(self, instruction: str, *, timestamp_ms: int = 0) -> WhisperItem:
        return self.whisper.queue(self.call_id, instruction, timestamp_ms=timestamp_ms)

    def prepare_agent_turn(self, draft_utterance: str, *, timestamp_ms: int = 0) -> tuple[str, str]:
        """Inject pending whispers as a private system note and sanitize outbound speech."""
        injected = self.whisper.inject_pending(self.call_id, timestamp_ms=timestamp_ms)
        note = self.whisper.build_private_system_note(injected)
        sanitized = self.whisper.sanitize_agent_utterance(draft_utterance, injected)
        if injected:
            self.whisper.consume_injected(self.call_id, timestamp_ms=timestamp_ms)
        return note, sanitized

    def record_agent_utterance(
        self,
        text: str,
        *,
        playback_completed: bool = False,
        timestamp_ms: int = 0,
    ) -> None:
        self.etiquette.record_agent_turn(text, playback_completed=playback_completed)
        self.transcript.append(
            TranscriptTurn(
                speaker="agent",
                text=text,
                lang=self.payload.lang,
                timestamp_ms=timestamp_ms,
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

    def finalize_result(self, *, sip_status: int | None = 200, duration_sec: float = 0.0) -> CallResult:
        """Produce the final evidence-backed `CallResult` and SMS Proof Receipt."""
        extraction: ExtractionOutput = extract_evidence(
            self.transcript,
            caller_lang=self.payload.caller_lang,
            sip_status=sip_status,
        )
        effective_dry_run = self.config.dry_run or self.payload.dry_run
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
        result = runtime.finalize_result(sip_status=200)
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

    # Hard duration safety cap inside the room lifecycle.
    await asyncio.sleep(min(config.max_duration_sec, DEFAULT_MAX_DURATION_SEC))
    decision = runtime.request_hangup()
    if decision.allowed and decision.wait_sec > 0:
        await asyncio.sleep(decision.wait_sec)


def build_worker_options(config: LiveKitAgentConfig | None = None) -> Any:
    """Build LiveKit `WorkerOptions` pinned to `agent_name='voice-inquiry-mcp'`."""
    cfg = config or LiveKitAgentConfig.from_env()
    agents = _require_livekit_agents()
    return agents.WorkerOptions(
        entrypoint_fnc=entrypoint,
        agent_name=cfg.agent_name,
    )


def main() -> None:
    """CLI entrypoint for launching the LiveKit Cloud worker."""
    agents = _require_livekit_agents()
    agents.cli.run_app(build_worker_options())


if __name__ == "__main__":
    main()
