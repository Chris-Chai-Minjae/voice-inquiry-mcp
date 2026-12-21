"""Shared recorded classifier outputs for unit tests."""

from __future__ import annotations

from voice_inquiry_mcp.classifier import ClassifierHold, ClassifierOutput, ClassifierStock
from voice_inquiry_mcp.models import TranscriptTurn

REAL_CALL_TURN = (
    "I'm-- Oh, um, hi. Just, you know, calling on behalf of Bindlebutt as an AI assistant. "
    "I should mention this is strictly a test simulation, not a real store inquiry. "
    "But, um, for this test, yes, we have it in stock and ready for pickup today"
)


def verdict(
    stock: str = "confirmed",
    hold: str = "not_asked",
    *,
    reason: str = "recorded",
    evidence_quote: str = "",
    latency_ms: float = 0.0,
    error: str | None = None,
) -> ClassifierOutput:
    return ClassifierOutput(
        stock=ClassifierStock(stock),
        hold=ClassifierHold(hold),
        evidence_quote=evidence_quote,
        reason=reason,
        latency_ms=latency_ms,
        error=error,
    )


_RECORDED: dict[str, tuple[str, str]] = {
    "Yes, we have it in stock.": ("confirmed", "not_asked"),
    "Yes, we have it in stock and ready for pickup.": ("confirmed", "not_asked"),
    "Yes, we have it in stock and ready for pickup today.": ("confirmed", "not_asked"),
    "Yes, we have it in stock and we can hold one for two hours.": ("confirmed", "agreed"),
    "Yes, we have it in stock now.": ("confirmed", "not_asked"),
    "We have it in stock.": ("confirmed", "not_asked"),
    REAL_CALL_TURN: ("confirmed", "not_asked"),
    "Yes.": ("confirmed", "not_asked"),
    "Yes": ("confirmed", "not_asked"),
    "네.": ("confirmed", "not_asked"),
    "네, 있어요.": ("confirmed", "not_asked"),
    "네, 재고 있습니다.": ("confirmed", "not_asked"),
    "예, 있습니다.": ("confirmed", "not_asked"),
    "はい。": ("confirmed", "not_asked"),
    "はい、在庫あります。": ("confirmed", "not_asked"),
    "Yes, we can hold one for two hours.": ("confirmed", "agreed"),
    "Yes, we can hold it for two hours.": ("confirmed", "agreed"),
    "Yes, we can hold it.": ("confirmed", "agreed"),
    "Yes, we can hold one.": ("confirmed", "agreed"),
    "Yes, no problem.": ("confirmed", "agreed"),
    "Sure, we can hold one.": ("confirmed", "agreed"),
    "No, we can't hold it.": ("confirmed", "declined"),
    "네, 두 시간 동안 보류할 수 있습니다.": ("confirmed", "agreed"),
    "네, 가능해요.": ("confirmed", "agreed"),
    "はい、大丈夫です。": ("confirmed", "agreed"),
    "네, 가능합니다.": ("confirmed", "agreed"),
    "예, 가능합니다.": ("confirmed", "agreed"),
    "네, 됩니다.": ("confirmed", "agreed"),
    "네, 그래요.": ("confirmed", "agreed"),
    "죄송하지만 보류는 안 됩니다.": ("uncertain", "declined"),
    "보류 불가입니다.": ("uncertain", "declined"),
    "보류해 드릴 수 없습니다.": ("uncertain", "declined"),
    "お取り置きはいたしかねます。": ("uncertain", "declined"),
    "お取り置き不可です。": ("uncertain", "declined"),
    "お取り置きはできません。": ("uncertain", "declined"),
    "Sorry, that item is currently sold out.": ("not_in_stock", "not_asked"),
    "Sorry, that item is sold out.": ("not_in_stock", "not_asked"),
    "That item is sold out.": ("not_in_stock", "not_asked"),
    "I think we have it in stock.": ("uncertain", "not_asked"),
    "Maybe next Tuesday we'll get a shipment.": ("uncertain", "not_asked"),
    "I'm not sure, let me check later and call back.": ("uncertain", "not_asked"),
    "Hello, this is Demo Store speaking.": ("uncertain", "unclear"),
    "Hello?": ("uncertain", "unclear"),
    "Um Hi there.": ("uncertain", "unclear"),
    "Just to clarify, this is a test simulation, you know, not a real store inquiry or inventory confirmation. And, um": (
        "uncertain",
        "unclear",
    ),
    "Yes?": ("uncertain", "unclear"),
    "Yes, one moment.": ("uncertain", "unclear"),
    "네, 잠시만요.": ("uncertain", "unclear"),
    "다 팔렸어요.": ("uncertain", "unclear"),
    "Actually no, it's sold out.": ("uncertain", "unclear"),
    "Nope, we don't have it anymore.": ("uncertain", "unclear"),
    "아니요, 품절이에요.": ("uncertain", "unclear"),
    "いいえ、在庫切れです。": ("uncertain", "unclear"),
    "We'd hold it, but we're out.": ("uncertain", "unclear"),
    "I could hold one if we had any.": ("uncertain", "unclear"),
    "I can hold one if it comes in tomorrow.": ("uncertain", "unclear"),
    "Yes, I can hold it, wait no, someone just bought it.": ("uncertain", "unclear"),
    "We can hold one, but actually I'm not sure we have it.": ("uncertain", "unclear"),
    "We can hold the last one, oh never mind it's gone.": ("uncertain", "unclear"),
    "Okay but it's damaged, I can hold it though.": ("uncertain", "unclear"),
    "Sure I'll hold it, assuming it's still back there.": ("uncertain", "unclear"),
    "お取り置きできますが、在庫がないかもしれません。": ("uncertain", "unclear"),
    "네 보류 가능한데 사실 지금 매장엔 없을 수도 있어요.": ("uncertain", "unclear"),
    "다 팔렸어요.": ("uncertain", "unclear"),
}


def recorded_classifier(
    turns: list[TranscriptTurn] | list[str],
    lang: str = "en-US",
) -> ClassifierOutput:
    texts: list[str] = []
    for turn in turns:
        text = turn.text if isinstance(turn, TranscriptTurn) else str(turn)
        if text.strip():
            texts.append(text.strip())
    if not texts:
        return verdict("uncertain", "unclear", reason="empty")
    last = texts[-1]
    if last in _RECORDED:
        stock, hold = _RECORDED[last]
        return verdict(stock, hold, evidence_quote=last)
    return verdict("uncertain", "unclear", reason="unrecorded", evidence_quote=last)
