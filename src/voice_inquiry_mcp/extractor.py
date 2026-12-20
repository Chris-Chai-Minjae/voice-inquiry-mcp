"""Anti-hallucination evidence extractor and SMS proof receipt renderer."""

from __future__ import annotations

import re
from dataclasses import dataclass

from voice_inquiry_mcp.models import InquiryStatus, IvrStep, SipDiagnostic, TranscriptTurn

# Ambiguous / hedging / non-current patterns ALWAYS force status=uncertain (never confirmed).
_UNCERTAIN_PATTERNS = (
    # English hedges
    "maybe",
    "might",
    "probably",
    "usually",
    "normally",
    "not sure",
    "let me check",
    "let me look",
    "let me see",
    "check later",
    "call back",
    "next tuesday",
    "didn't catch",
    "bad connection",
    "hard to hear",
    "another branch",
    "main store has",
    "could be",
    "possibly",
    "i think",
    "we think",
    "i guess",
    "i suppose",
    "i believe",
    "assume",
    "seems like",
    "looks like",
    "as far as i know",
    "pretty sure",
    "hopefully",
    "i hope",
    "supposedly",
    "should be",
    "believe so",
    "can't confirm",
    "cannot confirm",
    "unable to confirm",
    "hard to say",
    "according to the system",
    "system shows",
    "computer says",
    "couldn't find",
    "can't find",
    "shelf is empty",
    "never mind",
    "wait",
    "hang on",
    "one moment",
    "not exactly",
    "not really",
    "kind of",
    "sort of",
    "partially",
    "technically",
    "different color",
    "different colour",
    "display model",
    "damaged",
    "reserved",
    "spoken for",
    "on hold",
    "only one left",
    "not out of stock",
    "not sold out",
    "yesterday",
    "last week",
    "used to",
    "tomorrow",
    "next week",
    "arrives next",
    "getting more",
    "backorder",
    "order it online",
    "order online",
    "other location",
    "downtown store",
    # Korean hedges / non-current / doubts
    "아마",
    "있을 수도",
    "모르겠",
    "확인해",
    "확인 좀",
    "잘 안 들",
    "본점은 있",
    "다른 지점",
    "다시 전화",
    "나중에",
    "글쎄요",
    "불확실",
    "보통",
    "아닐 수도",
    "같아요",
    "듯해요",
    "확실하지",
    "잠시만",
    "잠깐",
    "기다려",
    "말씀하세요",
    "뭐라고요",
    "그럴걸요",
    "근데",
    "어제",
    "다음 주",
    "주문하시면",
    "온라인으로만",
    "다 팔렸",
    "안 남았",
    "하나도 안",
    "아니요",
    "아니오",
    # Japanese hedges / non-current / doubts
    "確認してみます",
    "確認します",
    "かもしれません",
    "たぶん",
    "おそらく",
    "普段は",
    "通常は",
    "分かりかねます",
    "わかりかねます",
    "聞こえにくい",
    "本店には",
    "別店舗",
    "折り返し",
    "と思います",
    "かと思います",
    "お待ちください",
    "少々",
    "ありがとうございます",
    "昨日",
    "来週",
    "でも",
    "売り切れました",
    "もうない",
    "違いました",
    "いや",
    "いえ",
    "ご確認",
)

# Clear denial patterns.
_DENIED_PATTERNS = (
    # English
    "out of stock",
    "sold out",
    "no stock",
    "don't have",
    "do not have",
    "not in stock",
    "no, it's not",
    "no, it is not",
    "not available",
    "unavailable",
    "none left",
    "none",
    "nothing",
    "ran out",
    "all out",
    "sold the last",
    "zero left",
    "zero units",
    "0 available",
    "discontinued",
    "not anymore",
    "not any more",
    "no longer",
    "don't carry",
    "do not carry",
    "don't stock",
    "never have",
    "gone",
    # Korean
    "품절",
    "없습니다",
    "없어요",
    "재고 없",
    "매진",
    "단종",
    "다 나갔",
    "다 팔렸",
    "안 남았",
    "하나도 안",
    "못 팔",
    "팔지 않",
    "취급 안",
    # Japanese
    "在庫切れ",
    "売り切れ",
    "ございません",
    "ありません",
    "取り扱いなし",
    "完売",
)

_NEGATION_RE = re.compile(
    r"(?:\b(?:not|no|never|don't|doesn't|can't|cannot|won't|isn't|aren't|neither|without|nope|nah|negative)\b|"
    r"않|못|없|아니|아니요|아니오|아뇨|아니다|아니에요|아녜요|ない|なく|ません|かねる|無理|だめ|いや)",
    re.IGNORECASE,
)
_KOREAN_AN_NEGATION_RE = re.compile(
    r"(?<![가-힣])안(?![가-힣])|(?<![가-힣])안(?=돼|됩|되|남|팔|있|가능)"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_QUESTION_END_RE = re.compile(r"[?？]\s*[\"')\]]*\s*$")
_HOLD_ON_RE = re.compile(r"\bhold\s+on\b", re.IGNORECASE)
_BARE_AFFIRMATIVE_RE = re.compile(
    r"^(?:yes|yep|yeah|yup|네|예|응|はい|ええ)[.!。！]?$",
    re.IGNORECASE,
)
_BARE_NEGATIVE_RE = re.compile(
    r"^(?:no|nope|nah|negative|never|아니요|아니오|아뇨|아니|아니다|아니에요|아녜요|"
    r"いいえ|いえ|いや|無理|だめ)[.!。！]?$",
    re.IGNORECASE,
)
_LEADING_YES_RE = re.compile(
    r"^(?:(?:yes|yeah|yep|yup)\b|(?:네|예|응|はい|ええ)(?=\s|[,，.!。！?？]|$))",
    re.IGNORECASE,
)
_IDIOMATIC_POSITIVE_RE = re.compile(
    r"(?:no problem|not a problem(?:\s+at\s+all)?|no worries|don't worry|do not worry|"
    r"can't believe|can not believe|couldn't believe)\b[,.!]?",
    re.IGNORECASE,
)
_HOLD_NEGATION_CLAUSE_RE = re.compile(
    r"(?:[,;]?\s*(?:but\s+|and\s+)?(?:we\s+|i\s+)?"
    r"(?:can't|cannot|can not|unable to|not able to|no)\s+hold\b[^.!?。！？]*[.!?。！？]?)",
    re.IGNORECASE,
)
_HOLD_ONLY_ACK = {
    "no",
    "nope",
    "sorry",
    "yes",
    "sure",
    "네",
    "예",
    "아니요",
    "아니오",
    "아뇨",
    "はい",
    "いいえ",
    "いえ",
}
_NON_ANSWER_MARKERS = (
    "hi there",
    "hello",
    "hey there",
    "good morning",
    "good afternoon",
    "good evening",
    "how can i help",
    "who is this",
    "who's calling",
    "what did you need",
    "what item",
    "what size",
    "are you a robot",
    "is this a prank",
    "a prank",
    "test simulation",
    "test scenario",
    "just to clarify",
    "to clarify",
    "this is a test",
    "not a real",
    "inventory confirmation",
    "calling on behalf",
    "this is the shoe store",
    "this is demo store",
    "go ahead",
    "one moment",
    "hold on",
    "hang on",
    "just a second",
    "wait a moment",
    "여보세요",
    "안녕하세요",
    "무엇을 도와",
    "말씀하세요",
    "뭐라고요",
    "잠시만",
    "もしもし",
    "お待ちください",
    "少々",
    "すみません",
)

# Clear confirmation patterns (only used when NO uncertain/denied marker is present).
_CONFIRMED_PATTERNS = (
    # English
    "in stock",
    "we have it",
    "we do have",
    "available now",
    "yes, we have",
    "units available",
    "left in stock",
    "ready for pickup",
    # Korean
    "재고 있습니다",
    "재고가 있습니다",
    "구매 가능",
    "수령 가능",
    "있어요",
    "보유 중",
    "남아 있습니다",
    # Japanese
    "在庫あります",
    "在庫がございます",
    "はい、ございます",
    "ご用意できます",
    "購入可能",
    "取り置き",
)


@dataclass(frozen=True)
class ExtractionOutput:
    status: InquiryStatus
    confidence: float
    evidence_quote: str | None
    translated_quote: str | None
    follow_up_needed: bool


@dataclass(frozen=True)
class _SentenceInfo:
    text: str
    is_question: bool
    confirmed: bool
    denied: bool
    uncertain: bool
    negation: bool
    bare_negative: bool


def _normalize_punctuation(quote: str) -> str:
    return quote.replace("。", "。 ").replace("？", "？ ").replace("！", "！ ")


def _split_sentences(quote: str) -> list[str]:
    text = _normalize_punctuation(quote)
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", text) if part.strip()]


def _strip_hold_negation(sentence: str) -> str:
    cleaned = _HOLD_NEGATION_CLAUSE_RE.sub(" ", sentence)
    token = cleaned.strip().strip(".,!;:。！？").lower()
    if token in _HOLD_ONLY_ACK:
        return ""
    return " ".join(cleaned.split())


def _has_korean_an_negation(sentence: str) -> bool:
    return bool(_KOREAN_AN_NEGATION_RE.search(sentence))


def _negation_after_first_confirmation(positive_text: str, lower: str) -> bool:
    positions = [lower.find(p) for p in _CONFIRMED_PATTERNS if p in lower]
    first_confirm = min(positions) if positions else None
    matches = list(_NEGATION_RE.finditer(positive_text))
    if _has_korean_an_negation(positive_text):
        spans = list(_KOREAN_AN_NEGATION_RE.finditer(positive_text))
        matches.extend(spans)
        if any(
            not _NEGATION_RE.search(
                positive_text[max(0, match.start() - 4) : match.end() + 4]
            )
            for match in spans
        ):
            if first_confirm is None:
                return True
            return any(match.start() >= first_confirm for match in spans)
    if first_confirm is None:
        return bool(matches) or _has_korean_an_negation(positive_text)
    return any(match.start() >= first_confirm for match in matches)


def _analyze_sentence(
    sentence: str,
    *,
    unpunctuated_long: bool = False,
) -> _SentenceInfo:
    stock_text = _strip_hold_negation(sentence)
    positive_text = _IDIOMATIC_POSITIVE_RE.sub(" ", stock_text)
    lower = positive_text.lower()
    is_question = bool(_QUESTION_END_RE.search(positive_text.strip()))
    confirmed = (not is_question) and any(p in lower for p in _CONFIRMED_PATTERNS)
    denied = any(p in lower for p in _DENIED_PATTERNS)
    uncertain = any(p in lower for p in _UNCERTAIN_PATTERNS) or bool(
        _HOLD_ON_RE.search(positive_text)
    )
    if unpunctuated_long and confirmed:
        negation = _negation_after_first_confirmation(positive_text, lower)
    else:
        negation = bool(_NEGATION_RE.search(positive_text)) or _has_korean_an_negation(
            positive_text
        )
    bare_negative = bool(_BARE_NEGATIVE_RE.fullmatch(positive_text.strip()))
    return _SentenceInfo(
        text=sentence,
        is_question=is_question,
        confirmed=confirmed,
        denied=denied,
        uncertain=uncertain,
        negation=negation,
        bare_negative=bare_negative,
    )


def downgrade_to_uncertain(
    extraction: ExtractionOutput,
    *,
    confidence: float = 0.45,
) -> ExtractionOutput:
    translated = extraction.translated_quote
    if translated:
        for old_prefix in (
            "[In stock / confirmed] ",
            "[Out of stock / denied] ",
            "[Uncertain / needs follow-up] ",
        ):
            if translated.startswith(old_prefix):
                translated = _label_for_status(InquiryStatus.UNCERTAIN) + translated[
                    len(old_prefix) :
                ]
                break
    return ExtractionOutput(
        status=InquiryStatus.UNCERTAIN,
        confidence=confidence,
        evidence_quote=extraction.evidence_quote,
        translated_quote=translated,
        follow_up_needed=True,
    )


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
    """Lightweight deterministic summary translation matching the final status."""
    if not quote:
        return ""
    src = (source_lang or "").lower()[:2]
    dst = (target_lang or "").lower()[:2]
    if src == dst or not dst:
        return quote
    if status is not None:
        return f"{_label_for_status(status)} {quote}"
    info = [_analyze_sentence(s) for s in _split_sentences(quote)]
    if any(i.uncertain or i.is_question for i in info):
        fallback = InquiryStatus.UNCERTAIN
    elif any(i.confirmed for i in info) and any(i.denied for i in info):
        fallback = InquiryStatus.UNCERTAIN
    elif any(i.denied for i in info):
        fallback = InquiryStatus.DENIED
    elif any(i.confirmed for i in info):
        fallback = InquiryStatus.CONFIRMED
    else:
        fallback = InquiryStatus.UNCERTAIN
    return f"{_label_for_status(fallback)} {quote}"


_HOLD_KEYWORDS = ("hold", "보류", "お取り置き", "取り置き", "取り置")


def is_hold_only_turn(text: str) -> bool:
    lower = (text or "").lower()
    if not any(k in lower for k in _HOLD_KEYWORDS):
        return False
    return not (
        any(p in lower for p in _CONFIRMED_PATTERNS)
        or any(p in lower for p in _DENIED_PATTERNS)
    )


def _normalize_lang_code(lang: str | None, default: str = "en-US") -> str:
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
            return _normalize_lang_code(turn.lang, default)
    return default


def transcript_has_retraction(transcript: list[TranscriptTurn]) -> bool:
    seen_confirmed = False
    for turn in transcript:
        if turn.speaker != "callee" or not turn.text.strip():
            continue
        if is_hold_only_turn(turn.text):
            continue
        out = extract_evidence([turn], allow_bare_affirmative=True)
        if out.status == InquiryStatus.CONFIRMED:
            seen_confirmed = True
        elif seen_confirmed:
            return True
    return False


def _extract_best_callee_quote(transcript: list[TranscriptTurn]) -> tuple[str, str]:
    callee_turns = [t for t in transcript if t.speaker == "callee" and t.text.strip()]
    if not callee_turns:
        return "", "en-US"
    # Prefer the most informative recent callee turn (skip bare greetings if others exist).
    greetings = {"hello", "hi", "여보세요", "もしもし", "안녕하세요"}
    substantive = [
        t
        for t in callee_turns
        if t.text.strip().rstrip(".!?,").lower() not in greetings
        and not is_hold_only_turn(t.text)
    ]
    chosen = substantive[-1] if substantive else callee_turns[-1]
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


def extract_evidence(
    transcript: list[TranscriptTurn],
    *,
    caller_lang: str = "en-US",
    sip_status: int | None = 200,
    allow_bare_affirmative: bool | None = None,
) -> ExtractionOutput:
    """Extract a conservative, anti-hallucination inquiry verdict from a transcript."""
    if sip_status is not None and sip_status != 200:
        return ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.1,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )

    quote, quote_lang = _extract_best_callee_quote(transcript)
    if not quote:
        return ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )

    if allow_bare_affirmative is None:
        allow_bare_affirmative = (
            len(transcript) == 1 and transcript[0].speaker == "callee"
        )
    if allow_bare_affirmative and _BARE_AFFIRMATIVE_RE.fullmatch(quote.strip()):
        return _build_output(
            InquiryStatus.CONFIRMED, 0.90, quote, quote_lang, caller_lang
        )

    sentences = _split_sentences(quote)
    unpunctuated_long = (
        len(sentences) == 1
        and len(quote.strip()) > 120
        and len(re.findall(r"[.!?。！？]", quote)) <= 1
    )
    infos = [
        _analyze_sentence(sentence, unpunctuated_long=unpunctuated_long)
        for sentence in sentences
    ]
    any_question = any(info.is_question for info in infos)
    any_uncertain = any(info.uncertain for info in infos)
    any_denied = any(info.denied for info in infos)
    any_negation = any(info.negation for info in infos)
    any_confirmed = any(info.confirmed for info in infos)
    any_bare_negative = any(info.bare_negative for info in infos)
    leading_yes = bool(_LEADING_YES_RE.match(_IDIOMATIC_POSITIVE_RE.sub(" ", quote).strip()))
    first_confirm = next(
        (index for index, info in enumerate(infos) if info.confirmed), None
    )
    post_confirm_bad = first_confirm is not None and any(
        info.negation or info.denied or info.uncertain or info.bare_negative
        for info in infos[first_confirm:]
    )

    if any_question:
        confidence = 0.45 if (any_confirmed or any_denied or any_negation) else 0.30
        return _build_output(
            InquiryStatus.UNCERTAIN, confidence, quote, quote_lang, caller_lang
        )
    if any_uncertain:
        confidence = 0.45 if (any_confirmed or any_denied) else 0.35
        return _build_output(
            InquiryStatus.UNCERTAIN, confidence, quote, quote_lang, caller_lang
        )
    if first_confirm is not None and post_confirm_bad:
        return _build_output(
            InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
        )
    if any_confirmed and any_denied:
        return _build_output(
            InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
        )
    if any_denied:
        korean_or_japanese = (quote_lang or "").lower().startswith(("ko", "ja"))
        if leading_yes and not korean_or_japanese:
            return _build_output(
                InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
            )
        return _build_output(
            InquiryStatus.DENIED, 0.88, quote, quote_lang, caller_lang
        )
    if any_confirmed:
        return _build_output(
            InquiryStatus.CONFIRMED, 0.90, quote, quote_lang, caller_lang
        )
    if leading_yes and any_bare_negative:
        return _build_output(
            InquiryStatus.UNCERTAIN, 0.45, quote, quote_lang, caller_lang
        )

    confidence = 0.35 if (any_negation or any_bare_negative) else 0.30
    return _build_output(
        InquiryStatus.UNCERTAIN, confidence, quote, quote_lang, caller_lang
    )


def is_non_answer_reply(text: str, extraction: ExtractionOutput) -> bool:
    """Return True for greetings/preambles/questions that carry no stock answer."""
    if extraction.status != InquiryStatus.UNCERTAIN:
        return False
    normalized = _normalize_punctuation(text or "")
    lower = normalized.lower()
    if any(marker in lower for marker in _NON_ANSWER_MARKERS):
        return True
    return any(_QUESTION_END_RE.search(sentence) for sentence in _split_sentences(text))


def hold_turn_invalidates_stock(text: str) -> bool:
    """Re-check stock on the hold answer and fail closed on stock doubt or denial."""
    cleaned_quote = (text or "").strip()
    if not cleaned_quote:
        return False
    hold_keywords = ("hold", "보류", "お取り置き", "取り置き", "取り置")
    stock_denial = (
        "out of stock",
        "sold out",
        "no stock",
        "don't have",
        "do not have",
        "not in stock",
        "품절",
        "재고 없",
        "재고가 없",
        "없어요",
        "在庫切れ",
        "売り切れ",
        "ありません",
        "다 팔렸",
        "안 남았",
        "하나도 안",
    )
    infos: list[_SentenceInfo] = []
    for sentence in _split_sentences(cleaned_quote):
        lower = sentence.lower()
        if any(k in lower for k in hold_keywords) and not any(
            p in lower for p in stock_denial
        ):
            continue
        infos.append(_analyze_sentence(sentence))
    return any(
        info.denied
        or info.uncertain
        or info.negation
        or info.bare_negative
        or info.is_question
        for info in infos
    )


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
