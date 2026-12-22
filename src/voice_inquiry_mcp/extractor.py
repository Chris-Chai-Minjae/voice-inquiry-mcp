"""Receipt helpers, quote extraction and SMS proof receipt rendering."""

from __future__ import annotations

from dataclasses import dataclass

from voice_inquiry_mcp.models import InquiryStatus, IvrStep, SipDiagnostic, TranscriptTurn


@dataclass(frozen=True)
class ExtractionOutput:
    status: InquiryStatus
    confidence: float
    evidence_quote: str | None
    translated_quote: str | None
    follow_up_needed: bool


def _label_for_status(status: InquiryStatus) -> str:
    if status == InquiryStatus.CONFIRMED:
        return "[In stock / confirmed]"
    if status == InquiryStatus.DENIED:
        return "[Out of stock / denied]"
    return "[Uncertain / needs follow-up]"


def _translate_quote(
    quote: str,
    source_lang: str,
    target_lang: str,
    status: InquiryStatus | None = None,
) -> str:
    if not quote:
        return ""
    src = (source_lang or "").lower()[:2]
    dst = (target_lang or "").lower()[:2]
    if src == dst or not dst:
        return quote
    if status is not None:
        return f"{_label_for_status(status)} {quote}"
    return f"{_label_for_status(InquiryStatus.UNCERTAIN)} {quote}"


def normalize_lang_code(lang: str | None, default: str = "en-US") -> str:
    raw = (lang or "").strip().lower()
    if raw.startswith("ko"):
        return "ko-KR"
    if raw.startswith("ja"):
        return "ja-JP"
    if raw.startswith("en"):
        return "en-US"
    return default if default in ("en-US", "ko-KR", "ja-JP") else "en-US"


def transcript_language(
    transcript: list[TranscriptTurn],
    default: str = "en-US",
) -> str:
    for turn in reversed(transcript):
        if turn.speaker == "callee" and (turn.lang or "").strip():
            return normalize_lang_code(turn.lang, default)
    return default


def _extract_best_callee_quote(transcript: list[TranscriptTurn]) -> tuple[str, str]:
    callee_turns = [
        turn for turn in transcript if turn.speaker == "callee" and turn.text.strip()
    ]
    if not callee_turns:
        return "", "en-US"
    chosen = callee_turns[-1]
    return chosen.text.strip(), chosen.lang


def _build_output(
    status: InquiryStatus,
    confidence: float,
    quote: str,
    quote_lang: str,
    caller_lang: str,
) -> ExtractionOutput:
    return ExtractionOutput(
        status=status,
        confidence=confidence,
        evidence_quote=quote,
        translated_quote=_translate_quote(quote, quote_lang, caller_lang, status),
        follow_up_needed=status == InquiryStatus.UNCERTAIN,
    )


def extraction_from_gate_outcome(
    outcome: object,
    transcript: list[TranscriptTurn],
    *,
    caller_lang: str = "en-US",
) -> ExtractionOutput:
    """Map a thin stock-answer decision to the public extraction shape."""
    quote, quote_lang = _extract_best_callee_quote(transcript)
    if outcome is None or not quote:
        return ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )
    status = getattr(outcome, "final_status", InquiryStatus.UNCERTAIN)
    if status == InquiryStatus.CONFIRMED:
        confidence = 0.90
    elif status == InquiryStatus.DENIED:
        confidence = 0.88
    elif getattr(outcome, "gate_reason", "") == "stale_transcript":
        confidence = 0.30
    else:
        confidence = 0.45
    return _build_output(status, confidence, quote, quote_lang, caller_lang)


def render_sms_receipt(
    *,
    target_name: str,
    target_number: str,
    item: str,
    status: InquiryStatus,
    confidence: float,
    evidence_quote: str | None,
    etiquette_verified: bool,
    ivr_path: list[IvrStep] | None = None,
    sip_diagnostic: SipDiagnostic | None = None,
    dry_run: bool = True,
) -> str:
    """Render a concise, human-readable SMS Proof Receipt."""
    tag = "[DRY-RUN] " if dry_run else ""
    label = status.value.upper()
    store = target_name or target_number
    parts = [
        f"{tag}Voice Inquiry Receipt: {store} ({target_number})",
        f"Item: {item or 'N/A'} | Status: {label} ({int(round(confidence * 100))}%)",
    ]
    if evidence_quote:
        parts.append(f'Evidence: "{evidence_quote}"')
    if sip_diagnostic and sip_diagnostic.code != 200:
        parts.append(f"SIP {sip_diagnostic.code}: {sip_diagnostic.action}")
    if ivr_path:
        digits = "->".join(step.digit_sent for step in ivr_path)
        parts.append(f"IVR: {digits}")
    parts.append(f"Etiquette: {'VERIFIED' if etiquette_verified else 'UNVERIFIED'}")
    return "\n".join(parts)
