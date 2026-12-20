"""Deterministic gate and tool contract for the realtime judge voice agent."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from voice_inquiry_mcp.extractor import (
    ExtractionOutput,
    _normalize_lang_code,
    extract_evidence,
    transcript_has_retraction,
    transcript_language,
)
from voice_inquiry_mcp.judge_line import JudgeLineConfig, build_judge_script
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn

REALTIME_MODEL = "openai/gpt-realtime-2.1"
REALTIME_VOICE = "marin"
REALTIME_SPEED = 1.08
REALTIME_VAD_THRESHOLD = 0.55
REALTIME_PREFIX_PADDING_MS = 260
REALTIME_SILENCE_DURATION_MS = 250
REALTIME_TRANSCRIPTION_MODEL = "gpt-4o-mini-transcribe"
REALTIME_REASONING_EFFORT = "minimal"
REALTIME_NOISE_REDUCTION = "near_field"
FIXED_OPENING_TEMPLATE = (
    "Hello, this is an AI assistant calling {store}. "
    "Do you have {item} in stock, and can you hold one for {hold}?"
)
REALTIME_INSTRUCTIONS = (
    "You are an AI phone assistant calling {store} about {item}. "
    "The app already gave the fixed AI-assistant disclosure and asked whether {store} "
    "has {item} in stock and can hold one for {hold}. "
    "Speak naturally and briefly, following the clerk's language (English, Korean, or Japanese). "
    "If the clerk greets you, gives a preamble, or asks a question back instead of answering "
    "the stock question, re-ask the {item} stock question naturally; never end the call for that. "
    "If stock is confirmed, ask whether they can hold one for {hold}. "
    "Whenever you have a stock or hold outcome, call record_stock_result(status, "
    "evidence_quote, hold): status is confirmed, denied, or uncertain; quote the clerk's exact "
    "relevant words in evidence_quote; hold is true, false, or null when hold has not been "
    "answered. If stock is confirmed and hold is still unknown, call record_stock_result with "
    "hold=null, then ask the hold question; after the answer, call it again with hold=true or "
    "false. Do not state a stock result or read a summary yourself: the app speaks the gated "
    "one-sentence summary. Only after the app has spoken the summary, say one short goodbye in "
    "the clerk's language and call finish_call. Never call any phone number. Never invent or "
    "assume a result."
)
def opening_speech_instruction(opening_text: str) -> str:
    return (
        "Say exactly this fixed AI-assistant disclosure and stock question, word for word, "
        f"then stop: {opening_text}"
    )


def summary_speech_instruction(summary_text: str) -> str:
    return (
        "Say exactly this gated one-sentence stock result, word for word, then stop: "
        f"{summary_text}"
    )


RECORD_STOCK_RESULT_TOOL: dict[str, Any] = {
    "name": "record_stock_result",
    "description": (
        "Record the clerk's stock and hold outcome. The app cross-checks it with the "
        "rule-based extractor and speaks the gated summary."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": ["confirmed", "denied", "uncertain"],
            },
            "evidence_quote": {
                "type": "string",
                "description": "The clerk's exact relevant words.",
            },
            "hold": {
                "type": ["boolean", "null"],
                "description": "True if the clerk agreed to the two-hour hold, false if "
                "declined, null if not answered or not applicable.",
            },
        },
        "required": ["status", "evidence_quote", "hold"],
    },
}
FINISH_CALL_TOOL: dict[str, Any] = {
    "name": "finish_call",
    "description": "End the call after a short goodbye following the gated summary.",
    "parameters": {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    },
}
HOLD_NONE_VALUES = {"", "null", "none", "unknown", "unclear", "not discussed", "n/a"}
_STATUS_MAP = {
    "confirmed": InquiryStatus.CONFIRMED,
    "confirm": InquiryStatus.CONFIRMED,
    "denied": InquiryStatus.DENIED,
    "deny": InquiryStatus.DENIED,
    "uncertain": InquiryStatus.UNCERTAIN,
    "unknown": InquiryStatus.UNCERTAIN,
    "unclear": InquiryStatus.UNCERTAIN,
}


def _clamp_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _parse_optional_bool(value: str | None) -> bool | None:
    if value is None or not value.strip():
        return None
    raw = value.strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return None


@dataclass(frozen=True)
class RealtimeVoiceSettings:
    model: str = REALTIME_MODEL
    voice: str = REALTIME_VOICE
    speed: float = REALTIME_SPEED
    vad_threshold: float = REALTIME_VAD_THRESHOLD
    prefix_padding_ms: int = REALTIME_PREFIX_PADDING_MS
    silence_duration_ms: int = REALTIME_SILENCE_DURATION_MS
    reasoning_effort: str = REALTIME_REASONING_EFFORT
    noise_reduction: str = REALTIME_NOISE_REDUCTION
    transcription_model: str = REALTIME_TRANSCRIPTION_MODEL
    transcription_language: str | None = None
    barge_in: bool = True
    prewarm: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "speed", _clamp_float(self.speed, REALTIME_SPEED, 0.25, 1.5)
        )
        object.__setattr__(
            self,
            "vad_threshold",
            _clamp_float(self.vad_threshold, REALTIME_VAD_THRESHOLD, 0.1, 0.99),
        )
        object.__setattr__(
            self,
            "prefix_padding_ms",
            _clamp_int(self.prefix_padding_ms, REALTIME_PREFIX_PADDING_MS, 0, 1000),
        )
        object.__setattr__(
            self,
            "silence_duration_ms",
            _clamp_int(self.silence_duration_ms, REALTIME_SILENCE_DURATION_MS, 150, 2000),
        )

    @classmethod
    def from_env(cls) -> "RealtimeVoiceSettings":
        return cls(
            model=os.getenv("JUDGE_REALTIME_MODEL", REALTIME_MODEL).strip()
            or REALTIME_MODEL,
            voice=os.getenv("JUDGE_REALTIME_VOICE", REALTIME_VOICE).strip()
            or REALTIME_VOICE,
            speed=_clamp_float(
                os.getenv("JUDGE_REALTIME_SPEED"), REALTIME_SPEED, 0.25, 1.5
            ),
            vad_threshold=_clamp_float(
                os.getenv("JUDGE_REALTIME_VAD_THRESHOLD"),
                REALTIME_VAD_THRESHOLD,
                0.1,
                0.99,
            ),
            prefix_padding_ms=_clamp_int(
                os.getenv("JUDGE_REALTIME_PREFIX_PADDING_MS"),
                REALTIME_PREFIX_PADDING_MS,
                0,
                1000,
            ),
            silence_duration_ms=_clamp_int(
                os.getenv("JUDGE_REALTIME_SILENCE_DURATION_MS"),
                REALTIME_SILENCE_DURATION_MS,
                150,
                2000,
            ),
            reasoning_effort=os.getenv(
                "JUDGE_REALTIME_REASONING_EFFORT", REALTIME_REASONING_EFFORT
            ).strip()
            or REALTIME_REASONING_EFFORT,
            noise_reduction=os.getenv(
                "JUDGE_REALTIME_NOISE_REDUCTION", REALTIME_NOISE_REDUCTION
            ).strip()
            or REALTIME_NOISE_REDUCTION,
            transcription_model=os.getenv(
                "JUDGE_REALTIME_TRANSCRIPTION_MODEL", REALTIME_TRANSCRIPTION_MODEL
            ).strip()
            or REALTIME_TRANSCRIPTION_MODEL,
            transcription_language=os.getenv(
                "JUDGE_REALTIME_TRANSCRIPTION_LANGUAGE", ""
            ).strip()
            or None,
            barge_in=_parse_optional_bool(os.getenv("JUDGE_REALTIME_BARGE_IN")) is not False,
            prewarm=_parse_optional_bool(os.getenv("JUDGE_REALTIME_PREWARM")) is not False,
        )


def fixed_opening_text(config: JudgeLineConfig | None = None) -> str:
    cfg = config or JudgeLineConfig()
    hold = "two hours" if cfg.hold_hours == 2 else f"{cfg.hold_hours} hours"
    return FIXED_OPENING_TEMPLATE.format(
        store=cfg.store_name,
        item=cfg.item,
        hold=hold,
    )


def realtime_instructions(config: JudgeLineConfig | None = None) -> str:
    cfg = config or JudgeLineConfig()
    hold = "two hours" if cfg.hold_hours == 2 else f"{cfg.hold_hours} hours"
    return REALTIME_INSTRUCTIONS.format(
        store=cfg.store_name,
        item=cfg.item,
        hold=hold,
    )


def normalize_tool_status(status: Any) -> tuple[InquiryStatus, bool]:
    raw = str(status or "").strip().lower()
    mapped = _STATUS_MAP.get(raw)
    if mapped is None:
        return InquiryStatus.UNCERTAIN, False
    return mapped, True


def normalize_tool_hold(hold: Any) -> tuple[bool | None, bool]:
    if hold is None:
        return None, True
    if isinstance(hold, bool):
        return hold, True
    raw = str(hold).strip().lower()
    if raw in ("true", "1", "yes", "y"):
        return True, True
    if raw in ("false", "0", "no", "n"):
        return False, True
    if raw in HOLD_NONE_VALUES:
        return None, True
    return None, False


def _normalize_text(text: Any) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    return clean.strip("\"'“”‘’ ")


@dataclass(frozen=True)
class RealtimeGateDecision:
    final_status: InquiryStatus
    tool_status: InquiryStatus
    tool_status_valid: bool
    extractor_status: InquiryStatus
    extractor_confidence: float
    agreement: bool
    gate_reason: str
    hold: bool | None
    hold_valid: bool
    hold_resolved: bool
    needs_hold_question: bool
    summary_text: str | None
    summary_lang: str
    follow_up_needed: bool
    evidence_quote: str | None
    tool_evidence_quote: str | None
    transcript_turns: int

    def tool_response(self) -> dict[str, Any]:
        if self.needs_hold_question:
            next_action = "ask_hold_question"
        elif self.summary_text:
            next_action = "say_goodbye_and_finish_call"
        else:
            next_action = "ask_stock_question"
        return {
            "ok": True,
            "final_status": self.final_status.value,
            "gate_reason": self.gate_reason,
            "tool_status": self.tool_status.value,
            "tool_status_valid": self.tool_status_valid,
            "extractor_status": self.extractor_status.value,
            "extractor_confidence": self.extractor_confidence,
            "agreement": self.agreement,
            "hold": self.hold,
            "hold_resolved": self.hold_resolved,
            "needs_hold_question": self.needs_hold_question,
            "spoken_summary": self.summary_text,
            "summary_source": "gated_result" if self.summary_text else None,
            "follow_up_needed": self.follow_up_needed,
            "next_action": next_action,
        }

    def to_json(self) -> str:
        return json.dumps(self.tool_response(), ensure_ascii=False)


def resolve_caller_language(
    text: str,
    language: str | None = None,
    *,
    default: str = "en-US",
) -> str:
    has_hangul = any("\uac00" <= ch <= "\ud7a3" for ch in text)
    has_japanese_kana = any(
        "\u3040" <= ch <= "\u30ff" for ch in text
    )
    raw = (language or "").strip().lower()
    if has_hangul:
        return "ko-KR"
    if has_japanese_kana:
        return "ja-JP"
    if raw:
        return _normalize_lang_code(raw, default)
    return default


class RealtimeJudgeGate:
    """Cross-check the realtime model's tool result against the rule-based extractor."""

    def __init__(
        self,
        config: JudgeLineConfig | None = None,
        *,
        caller_lang: str = "en-US",
    ) -> None:
        self.config = config or JudgeLineConfig()
        self.caller_lang = caller_lang
        self.transcript: list[TranscriptTurn] = []
        self.decisions: list[RealtimeGateDecision] = []
        self.tool_results: list[dict[str, Any]] = []
        self.final_decision: RealtimeGateDecision | None = None
        self.summary_spoken: bool = False
        self.finished: bool = False
        self.end_reason: str = ""

    def record_callee_turn(self, text: str, *, language: str | None = None) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        lang = resolve_caller_language(clean, language, default=self.caller_lang)
        self.transcript.append(
            TranscriptTurn(speaker="callee", text=clean, lang=lang)
        )

    def _evidence_ok(self, evidence_quote: Any) -> tuple[bool, str]:
        quote_norm = _normalize_text(evidence_quote)
        if not quote_norm:
            return False, "missing_evidence"
        haystack = " ".join(_normalize_text(turn.text) for turn in self.transcript)
        if quote_norm not in haystack:
            return False, "evidence_mismatch"
        return True, "ok"

    def record_stock_result(
        self,
        status: Any,
        evidence_quote: Any = "",
        hold: Any = None,
    ) -> RealtimeGateDecision:
        """Apply the honesty gate to one model tool call."""
        tool_status, status_valid = normalize_tool_status(status)
        hold_value, hold_valid = normalize_tool_hold(hold)
        evidence_text = str(evidence_quote or "").strip()
        extractor: ExtractionOutput = extract_evidence(
            self.transcript,
            caller_lang=self.caller_lang,
        )
        retraction = transcript_has_retraction(self.transcript)

        agreement = tool_status == extractor.status
        gate_reason = "agreed"
        final_status = tool_status if agreement else InquiryStatus.UNCERTAIN
        if not agreement:
            gate_reason = "disagreement"
        if not status_valid:
            final_status = InquiryStatus.UNCERTAIN
            gate_reason = "invalid_tool_status"
        if not hold_valid:
            final_status = InquiryStatus.UNCERTAIN
            gate_reason = "invalid_hold"
        if retraction:
            final_status = InquiryStatus.UNCERTAIN
            gate_reason = "retraction"
        if final_status == InquiryStatus.CONFIRMED:
            evidence_ok, evidence_reason = self._evidence_ok(evidence_text)
            if not evidence_ok:
                final_status = InquiryStatus.UNCERTAIN
                gate_reason = evidence_reason

        summary_lang = transcript_language(self.transcript, default=self.caller_lang)
        script = build_judge_script(
            summary_lang,
            item=self.config.item,
            store_name=self.config.store_name,
            hold_hours=self.config.hold_hours,
        )
        needs_hold_question = False
        hold_resolved = True
        summary_text: str | None
        if final_status == InquiryStatus.CONFIRMED:
            if hold_value is None:
                needs_hold_question = True
                hold_resolved = False
                summary_text = None
                if gate_reason == "agreed":
                    gate_reason = "hold_question_required"
            else:
                hold_resolved = True
                summary_text = (
                    script.summary_confirmed
                    if hold_value
                    else script.summary_confirmed_no_hold
                )
        elif final_status == InquiryStatus.DENIED:
            summary_text = script.summary_denied
            hold_resolved = True
            hold_value = None
        else:
            summary_text = script.summary_uncertain
            hold_resolved = False
            hold_value = None

        decision = RealtimeGateDecision(
            final_status=final_status,
            tool_status=tool_status,
            tool_status_valid=status_valid,
            extractor_status=extractor.status,
            extractor_confidence=extractor.confidence,
            agreement=agreement,
            gate_reason=gate_reason,
            hold=hold_value,
            hold_valid=hold_valid,
            hold_resolved=hold_resolved,
            needs_hold_question=needs_hold_question,
            summary_text=summary_text,
            summary_lang=script.lang,
            follow_up_needed=final_status == InquiryStatus.UNCERTAIN,
            evidence_quote=extractor.evidence_quote or evidence_text or None,
            tool_evidence_quote=evidence_text or None,
            transcript_turns=len(self.transcript),
        )
        self.decisions.append(decision)
        self.tool_results.append(
            {
                "tool_status": tool_status.value,
                "tool_status_valid": status_valid,
                "hold": hold_value,
                "hold_valid": hold_valid,
                "evidence_quote_present": bool(evidence_text),
            }
        )
        if summary_text is not None:
            self.final_decision = decision
        return decision

    def mark_summary_spoken(self) -> None:
        self.summary_spoken = True

    def mark_finished(self, reason: str = "completed") -> None:
        self.finished = True
        self.end_reason = reason

    def final_payload(self) -> dict[str, Any]:
        decision = self.final_decision
        return {
            "final_status": decision.final_status.value if decision else None,
            "gate_reason": decision.gate_reason if decision else None,
            "summary_text": decision.summary_text if decision else None,
            "summary_spoken": self.summary_spoken,
            "end_reason": self.end_reason or "no_result",
            "tool_results": list(self.tool_results),
            "transcript_turns": len(self.transcript),
            "finished": self.finished,
        }
