"""Deterministic gate and tool contract for the realtime judge voice agent."""

from __future__ import annotations

import difflib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from voice_inquiry_mcp.classifier import (
    ClassifierHold,
    ClassifierOutput,
    ClassifierStock,
)
from voice_inquiry_mcp.extractor import (
    VetoDecision,
    _negation_spans,
    is_non_answer_reply,
    normalize_lang_code,
    transcript_language,
    veto_hold_turns,
    veto_stock_transcript,
)
from voice_inquiry_mcp.judge_line import JudgeLineConfig, build_judge_script
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn
from voice_inquiry_mcp.speech_text import normalize_tts_text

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
    "The app itself speaks every fixed line: the AI-assistant disclosure and stock question, "
    "any re-ask, the hold question, the gated one-sentence summary, and the goodbye. "
    "Never speak a stock or hold result yourself. "
    "On each clerk turn, call record_stock_result(status, evidence_quote, hold): status is "
    "confirmed, denied, or uncertain; evidence_quote is the clerk's exact relevant words; "
    "hold is true, false, or null when hold has not been answered. "
    "If the clerk greets you, gives a preamble, or asks a question back instead of answering "
    "the stock question, call record_stock_result with status uncertain, their exact words as "
    "evidence_quote, and hold=null; the app will re-ask once and never end the call for that. "
    "If stock is confirmed, call record_stock_result with hold=null, then the app asks the hold "
    "question; after the clerk answers it, call record_stock_result again with hold=true or "
    "false. The app speaks the gated one-sentence summary and goodbye, then hangs up. "
    "Never call any phone number. Never invent or assume a result."
)
MAX_STOCK_REASKS = 1


def fixed_opening_text(config: JudgeLineConfig | None = None) -> str:
    cfg = config or JudgeLineConfig()
    hold = "two hours" if cfg.hold_hours == 2 else f"{cfg.hold_hours} hours"
    return FIXED_OPENING_TEMPLATE.format(
        store=normalize_tts_text(cfg.store_name),
        item=normalize_tts_text(cfg.item),
        hold=hold,
    )


RECORD_STOCK_RESULT_TOOL: dict[str, Any] = {
    "name": "record_stock_result",
    "description": (
        "Record the clerk's stock and hold outcome. The app combines it with an "
        "independent classifier and rule veto and speaks the gated summary."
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


def realtime_instructions(config: JudgeLineConfig | None = None) -> str:
    cfg = config or JudgeLineConfig()
    hold = "two hours" if cfg.hold_hours == 2 else f"{cfg.hold_hours} hours"
    return REALTIME_INSTRUCTIONS.format(
        store=normalize_tts_text(cfg.store_name),
        item=normalize_tts_text(cfg.item),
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


_HYPHEN_JOIN_RE = re.compile(r"(?<=[A-Za-z0-9])[-–—－−](?=[A-Za-z0-9])")


def _normalize_evidence_text(text: Any) -> str:
    return _normalize_text(text).strip(".,!?;:。、！？")


@dataclass(frozen=True)
class RealtimeGateDecision:
    final_status: InquiryStatus
    tool_status: InquiryStatus
    tool_status_valid: bool
    classifier_status: ClassifierStock
    classifier_hold: ClassifierHold
    classifier_reason: str
    classifier_evidence_quote: str
    classifier_error: str | None
    classifier_latency_ms: float
    vetoed: bool
    veto_reason: str | None
    veto_detail: str | None
    evidence_ok: bool | None
    agreement: bool
    gate_reason: str
    hold: bool | None
    hold_valid: bool
    hold_resolved: bool
    hold_unparsed: bool
    needs_hold_question: bool
    summary_text: str | None
    summary_lang: str
    follow_up_needed: bool
    evidence_quote: str | None
    tool_evidence_quote: str | None
    transcript_turns: int
    reask: bool = False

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
            "classifier_status": self.classifier_status.value,
            "classifier_hold": self.classifier_hold.value,
            "classifier_reason": self.classifier_reason,
            "classifier_error": self.classifier_error,
            "classifier_latency_ms": round(self.classifier_latency_ms, 1),
            "vetoed": self.vetoed,
            "veto_reason": self.veto_reason,
            "veto_detail": self.veto_detail,
            "evidence_ok": self.evidence_ok,
            "agreement": self.agreement,
            "hold": self.hold,
            "hold_resolved": self.hold_resolved,
            "hold_unparsed": self.hold_unparsed,
            "needs_hold_question": self.needs_hold_question,
            "spoken_summary": self.summary_text,
            "summary_source": "gated_result" if self.summary_text else None,
            "follow_up_needed": self.follow_up_needed,
            "reask": self.reask,
            "next_action": next_action,
        }

    def to_json(self) -> str:
        return json.dumps(self.tool_response(), ensure_ascii=False)


_CLASSIFIER_STATUS_MAP = {
    ClassifierStock.CONFIRMED: InquiryStatus.CONFIRMED,
    ClassifierStock.NOT_IN_STOCK: InquiryStatus.DENIED,
    ClassifierStock.UNCERTAIN: InquiryStatus.UNCERTAIN,
}


def classifier_inquiry_status(stock: ClassifierStock) -> InquiryStatus:
    return _CLASSIFIER_STATUS_MAP[stock]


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
        return normalize_lang_code(raw, default)
    return default


class RealtimeJudgeGate:
    """Gate the realtime model's tool result with a classifier, veto, and evidence."""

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
        self.awaiting_hold_answer: bool = False
        self.hold_question_turn_index: int | None = None
        self.reask_count: int = 0

    def record_callee_turn(self, text: str, *, language: str | None = None) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        lang = resolve_caller_language(clean, language, default=self.caller_lang)
        self.transcript.append(
            TranscriptTurn(speaker="callee", text=clean, lang=lang)
        )

    @staticmethod
    def _negation_tokens(tokens: list[str]) -> Counter[str]:
        negation_words = {
            "not",
            "no",
            "never",
            "nothing",
            "none",
            "nobody",
            "nowhere",
            "neither",
            "nor",
            "without",
            "nope",
            "nah",
            "negative",
            "cannot",
            "dont",
            "doesnt",
            "didnt",
            "isnt",
            "arent",
            "cant",
            "wont",
            "couldnt",
            "wouldnt",
            "shouldnt",
            "havent",
            "hasnt",
            "hadnt",
            "wasnt",
            "werent",
        }
        return Counter(
            token
            for token in tokens
            if token in negation_words or token.endswith("n't")
        )

    @classmethod
    def _token_window_overlap(
        cls, quote_tokens: list[str], hay_tokens: list[str]
    ) -> tuple[float, bool]:
        if len(quote_tokens) > len(hay_tokens):
            ratio = difflib.SequenceMatcher(
                None, quote_tokens, hay_tokens, autojunk=False
            ).ratio()
            return (
                ratio,
                cls._negation_tokens(quote_tokens)
                == cls._negation_tokens(hay_tokens),
            )
        best_ratio = 0.0
        best_negation_ok = True
        for start in range(0, len(hay_tokens) - len(quote_tokens) + 1):
            window = hay_tokens[start : start + len(quote_tokens)]
            ratio = difflib.SequenceMatcher(
                None, quote_tokens, window, autojunk=False
            ).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_negation_ok = cls._negation_tokens(
                    quote_tokens
                ) == cls._negation_tokens(window)
        return best_ratio, best_negation_ok

    @classmethod
    def _ordered_overlap(cls, quote_norm: str, haystack: str) -> tuple[float, bool]:
        if quote_norm.isascii():
            quote_tokens = re.findall(r"[a-z0-9']+", quote_norm)
            if len(quote_tokens) < 2:
                return 0.0, True
            joined_quote = re.findall(
                r"[a-z0-9']+", _HYPHEN_JOIN_RE.sub("", quote_norm)
            )
            quote_variants = [quote_tokens]
            if joined_quote != quote_tokens:
                quote_variants.append(joined_quote)
            hay_tokens = re.findall(r"[a-z0-9']+", haystack)
            joined_hay = re.findall(r"[a-z0-9']+", _HYPHEN_JOIN_RE.sub("", haystack))
            hay_variants = [hay_tokens]
            if joined_hay != hay_tokens:
                hay_variants.append(joined_hay)
            best_ratio = 0.0
            best_negation_ok = True
            for variant_quote in quote_variants:
                if len(variant_quote) < 2:
                    continue
                for variant_hay in hay_variants:
                    ratio, negation_ok = cls._token_window_overlap(
                        variant_quote, variant_hay
                    )
                    if ratio > best_ratio or (
                        ratio == best_ratio
                        and negation_ok
                        and not best_negation_ok
                    ):
                        best_ratio = ratio
                        best_negation_ok = negation_ok
            return best_ratio, best_negation_ok
        compact = re.sub(r"\s+", "", quote_norm)
        hay_compact = re.sub(r"\s+", "", haystack)
        if len(compact) < 4:
            return 0.0, True
        best_ratio = 0.0
        best_negation_ok = True
        max_start = max(0, len(hay_compact) - len(compact))
        for start in range(0, max_start + 1):
            window = hay_compact[start : start + len(compact)]
            ratio = difflib.SequenceMatcher(
                None, compact, window, autojunk=False
            ).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_negation_ok = len(_negation_spans(compact)) == len(
                    _negation_spans(window)
                )
        return best_ratio, best_negation_ok

    @classmethod
    def _evidence_overlap(cls, quote_norm: str, haystack: str) -> float:
        return cls._ordered_overlap(quote_norm, haystack)[0]

    def _evidence_ok(self, evidence_quote: Any) -> tuple[bool, str]:
        quote_norm = _normalize_evidence_text(evidence_quote)
        if not quote_norm:
            return False, "missing_evidence"
        if len(quote_norm) < 2:
            exact_turn = any(
                quote_norm == _normalize_evidence_text(turn.text)
                for turn in self.transcript
            )
            if not exact_turn:
                return False, "evidence_too_weak"
        ascii_only = quote_norm.isascii()
        best_overlap = 0.0
        best_negation_ok = True
        for turn in self.transcript:
            haystack = _normalize_evidence_text(turn.text)
            if quote_norm == haystack:
                return True, "ok"
            if ascii_only:
                if re.search(
                    r"(?<![a-z0-9])" + re.escape(quote_norm) + r"(?![a-z0-9])",
                    haystack,
                ):
                    return True, "ok"
            elif quote_norm in haystack:
                return True, "ok"
            overlap, negation_ok = self._ordered_overlap(quote_norm, haystack)
            if overlap > best_overlap:
                best_overlap = overlap
                best_negation_ok = negation_ok
        if best_overlap >= 0.85 and best_negation_ok:
            return True, "ok"
        return False, "evidence_mismatch"

    def _latest_non_answer(self, classifier_status: ClassifierStock) -> bool:
        if not self.transcript:
            return False
        last_turn = self.transcript[-1]
        return is_non_answer_reply(
            last_turn.text, classifier_inquiry_status(classifier_status)
        )

    def record_stock_result(
        self,
        status: Any,
        evidence_quote: Any = "",
        hold: Any = None,
        *,
        stale_transcript: bool = False,
        classifier: ClassifierOutput | None = None,
    ) -> RealtimeGateDecision:
        """Apply the four-part gate (tool, classifier, veto, evidence) to one tool call."""
        tool_status, status_valid = normalize_tool_status(status)
        hold_value, hold_valid = normalize_tool_hold(hold)
        evidence_text = str(evidence_quote or "").strip()
        if classifier is None:
            classifier = ClassifierOutput.uncertain(error="missing_classifier")

        awaiting_hold = (
            self.awaiting_hold_answer and self.hold_question_turn_index is not None
        )
        stock_transcript = self.transcript
        hold_turns: list[TranscriptTurn] = []
        if awaiting_hold:
            assert self.hold_question_turn_index is not None
            stock_transcript = self.transcript[: self.hold_question_turn_index]
            hold_turns = self.transcript[self.hold_question_turn_index :]
            if not hold_turns:
                stale_transcript = True

        stock_veto = veto_stock_transcript(stock_transcript)
        hold_veto = veto_hold_turns(hold_turns) if hold_turns else VetoDecision(False)
        classifier_status = classifier.stock
        cls_status = classifier_inquiry_status(classifier_status)
        agreement = tool_status == cls_status
        gate_reason = "agreed" if agreement else "disagreement"
        final_status = InquiryStatus.UNCERTAIN
        evidence_ok: bool | None = None
        hold_unparsed = False
        hold_answer: bool | None = None

        if not status_valid:
            gate_reason = "invalid_tool_status"
        elif not hold_valid:
            gate_reason = "invalid_hold"
        elif stale_transcript:
            gate_reason = "stale_transcript"
        elif classifier.error:
            gate_reason = "classifier_error"
        elif (
            tool_status == InquiryStatus.DENIED
            and cls_status == InquiryStatus.DENIED
        ):
            final_status = InquiryStatus.DENIED
            gate_reason = "agreed"
        elif (
            tool_status == InquiryStatus.CONFIRMED
            and cls_status == InquiryStatus.CONFIRMED
        ):
            if stock_veto.vetoed:
                gate_reason = f"veto_{stock_veto.reason}"
            else:
                evidence_ok, evidence_reason = self._evidence_ok(evidence_text)
                if evidence_ok:
                    final_status = InquiryStatus.CONFIRMED
                    gate_reason = "agreed"
                else:
                    gate_reason = evidence_reason
        else:
            gate_reason = "agreed" if agreement else "disagreement"

        if (
            awaiting_hold
            and hold_turns
            and not stale_transcript
            and status_valid
            and hold_valid
            and not classifier.error
            and final_status != InquiryStatus.DENIED
        ):
            if hold_veto.vetoed:
                final_status = InquiryStatus.UNCERTAIN
                gate_reason = "retraction"
                hold_value = None
            elif (
                final_status == InquiryStatus.CONFIRMED
                and classifier.hold == ClassifierHold.CONDITIONAL
            ):
                final_status = InquiryStatus.UNCERTAIN
                gate_reason = "hold_conditional"
                hold_value = None

        if final_status == InquiryStatus.CONFIRMED:
            if awaiting_hold and hold_turns:
                if classifier.hold == ClassifierHold.AGREED:
                    hold_answer = True
                elif classifier.hold == ClassifierHold.DECLINED:
                    hold_answer = False
                if hold_answer is None:
                    hold_value = None
                    hold_unparsed = True
                    gate_reason = "hold_unparsed"
                elif hold_value is not None and hold_value != hold_answer:
                    final_status = InquiryStatus.UNCERTAIN
                    gate_reason = "hold_disagreement"
                    hold_value = None
                else:
                    hold_value = hold_answer
            else:
                if classifier.hold == ClassifierHold.AGREED:
                    hold_answer = True
                elif classifier.hold == ClassifierHold.DECLINED:
                    hold_answer = False
                if hold_answer is None:
                    hold_value = None
                elif hold_value is not None and hold_value != hold_answer:
                    final_status = InquiryStatus.UNCERTAIN
                    gate_reason = "hold_disagreement"
                    hold_value = None
                else:
                    hold_value = hold_answer

        summary_lang = transcript_language(self.transcript, default=self.caller_lang)
        script = build_judge_script(
            summary_lang,
            item=self.config.item,
            store_name=self.config.store_name,
            hold_hours=self.config.hold_hours,
        )
        needs_hold_question = False
        hold_resolved = False
        reask = False
        summary_text: str | None
        if final_status == InquiryStatus.CONFIRMED:
            if not awaiting_hold and hold_value is None:
                needs_hold_question = True
                hold_resolved = False
                summary_text = None
                if gate_reason == "agreed":
                    gate_reason = "hold_question_required"
                if not self.awaiting_hold_answer:
                    self.awaiting_hold_answer = True
                    self.hold_question_turn_index = len(self.transcript)
            elif hold_value is not None:
                hold_resolved = True
                hold_unparsed = False
                self.awaiting_hold_answer = False
                self.hold_question_turn_index = None
                summary_text = (
                    script.summary_confirmed
                    if hold_value
                    else script.summary_confirmed_no_hold
                )
            else:
                hold_resolved = False
                hold_unparsed = True
                gate_reason = "hold_unparsed"
                self.awaiting_hold_answer = False
                self.hold_question_turn_index = None
                summary_text = script.summary_confirmed_hold_unknown
        elif final_status == InquiryStatus.DENIED:
            summary_text = script.summary_denied
            hold_resolved = True
            hold_value = None
            hold_unparsed = False
            self.awaiting_hold_answer = False
            self.hold_question_turn_index = None
        else:
            self.awaiting_hold_answer = False
            self.hold_question_turn_index = None
            hold_resolved = False
            hold_value = None
            if not awaiting_hold and self.reask_count < MAX_STOCK_REASKS:
                if self._latest_non_answer(classifier_status):
                    self.reask_count += 1
                    reask = True
                    summary_text = None
                    if gate_reason in ("agreed", "disagreement"):
                        gate_reason = "non_answer_reask"
            if not reask:
                summary_text = script.summary_uncertain

        veto_reason = stock_veto.reason if stock_veto.vetoed else None
        veto_detail = stock_veto.detail if stock_veto.vetoed else None
        decision = RealtimeGateDecision(
            final_status=final_status,
            tool_status=tool_status,
            tool_status_valid=status_valid,
            classifier_status=classifier_status,
            classifier_hold=classifier.hold,
            classifier_reason=classifier.reason,
            classifier_evidence_quote=classifier.evidence_quote,
            classifier_error=classifier.error,
            classifier_latency_ms=classifier.latency_ms,
            vetoed=stock_veto.vetoed,
            veto_reason=veto_reason,
            veto_detail=veto_detail,
            evidence_ok=evidence_ok,
            agreement=agreement,
            gate_reason=gate_reason,
            hold=hold_value,
            hold_valid=hold_valid,
            hold_resolved=hold_resolved,
            hold_unparsed=hold_unparsed,
            needs_hold_question=needs_hold_question,
            summary_text=summary_text,
            summary_lang=script.lang,
            follow_up_needed=final_status == InquiryStatus.UNCERTAIN,
            evidence_quote=classifier.evidence_quote or evidence_text or None,
            tool_evidence_quote=evidence_text or None,
            transcript_turns=len(self.transcript),
            reask=reask,
        )
        self.decisions.append(decision)
        self.tool_results.append(
            {
                "tool_status": tool_status.value,
                "tool_status_valid": status_valid,
                "hold": hold_value,
                "hold_valid": hold_valid,
                "evidence_quote_present": bool(evidence_text),
                "classifier_status": classifier_status.value,
                "classifier_hold": classifier.hold.value,
                "classifier_error": classifier.error,
                "veto_reason": veto_reason,
                "evidence_ok": evidence_ok,
                "gate_reason": gate_reason,
            }
        )
        if summary_text is not None:
            self.final_decision = decision
        return decision

    def request_finish(
        self,
        reason: str = "completed",
        *,
        near_cap: bool = False,
    ) -> dict[str, Any]:
        """Allow hang-up only after the gated summary played, unless the call is near its cap."""
        if not self.summary_spoken and not near_cap:
            return {
                "ok": False,
                "error": "summary_not_spoken",
                "summary_spoken": False,
            }
        self.mark_finished(reason or "completed")
        return {
            "ok": True,
            "summary_spoken": self.summary_spoken,
            "near_cap": near_cap,
        }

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
