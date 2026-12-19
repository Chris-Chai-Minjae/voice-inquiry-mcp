"""IVR DTMF navigator with auto, guided, and preset modes + audit log."""

from __future__ import annotations

import re
from dataclasses import dataclass

from voice_inquiry_mcp.models import IvrMode, IvrStep

DEFAULT_MAX_RETRIES = 2

_INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("inventory", ("inventory", "stock", "availability", "product", "재고", "상품", "在庫", "商品")),
    ("store", ("store", "branch", "counter", "매장", "지점", "店舗", "売り場")),
    ("agent", ("operator", "representative", "staff", "agent", "counselor", "상담원", "직원", "연결", "オペレーター", "担当", "スタッフ")),
)

_RETRY_PROMPT_MARKERS = (
    "invalid",
    "did not understand",
    "didn't understand",
    "try again",
    "unrecognized",
    "잘못",
    "다시 입력",
    "다시 선택",
    "聞き取れ",
    "もう一度",
)

_DIGIT_OPTION_RE = re.compile(
    r"(?:press\s+([0-9*#])\s+(?:for|to)\s+([^.,;]+))|"
    r"(?:for\s+([^.,;]+?)\s+press\s+([0-9*#]))|"
    r"([^.,;\n]+?)\s*(?:은|는|이|가)?\s*([0-9*#])번|"
    r"([^.,;\n]+?)\s*(?:は)\s*([0-9*#])番?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class IvrDecision:
    digit: str | None
    reason: str
    escalated: bool = False
    step: IvrStep | None = None


class IvrNavigator:
    """Navigates multi-stage IVR/ARS menus with a strict retry cap and audit trail."""

    def __init__(
        self,
        *,
        mode: IvrMode = IvrMode.AUTO,
        preset_digits: list[str] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self.mode = mode
        self.preset_digits = list(preset_digits or [])
        self.max_retries = max(0, int(max_retries))
        self._preset_idx = 0
        self._retries_used = 0
        self.path: list[IvrStep] = []

    def is_retry_prompt(self, prompt: str) -> bool:
        lower = (prompt or "").lower()
        return any(marker in lower for marker in _RETRY_PROMPT_MARKERS)

    def _infer_digit(self, prompt: str) -> tuple[str | None, str]:
        options: list[tuple[str, str]] = []
        for match in _DIGIT_OPTION_RE.finditer(prompt or ""):
            if match.group(1):
                options.append((match.group(1), match.group(2).strip().lower()))
            elif match.group(4):
                options.append((match.group(4), match.group(3).strip().lower()))
            elif match.group(6):
                options.append((match.group(6), match.group(5).strip().lower()))
            elif match.group(8):
                options.append((match.group(8), match.group(7).strip().lower()))

        for intent, keywords in _INTENT_KEYWORDS:
            for digit, label in options:
                if any(kw in label for kw in keywords):
                    return digit, f"Matched {intent} option '{label}' in prompt."

        # Fallback: check for explicit fallback/operator '0'.
        lower = (prompt or "").lower()
        if "0" in lower and ("operator" in lower or "상담원" in lower or "担当" in lower):
            return "0", "Selected operator fallback digit '0'."

        return None, "No matching menu option found in prompt."

    def next_step(
        self,
        prompt: str,
        *,
        timestamp_ms: int = 0,
        guided_digit: str | None = None,
        guided_reason: str | None = None,
    ) -> IvrDecision:
        """Determine the next DTMF digit for `prompt` and append it to `path`."""
        is_retry = self.is_retry_prompt(prompt)
        if is_retry:
            self._retries_used += 1
            if self._retries_used > self.max_retries:
                return IvrDecision(
                    digit=None,
                    reason=(
                        f"Max IVR retries exceeded ({self.max_retries}); "
                        "aborting DTMF navigation."
                    ),
                    escalated=True,
                )
        attempt = self._retries_used + 1 if is_retry else 1

        digit: str | None = None
        reason = ""

        if self.mode == IvrMode.PRESET:
            if self._preset_idx < len(self.preset_digits):
                digit = self.preset_digits[self._preset_idx]
                self._preset_idx += 1
                reason = f"Preset sequence digit #{self._preset_idx}."
            else:
                reason = "Preset DTMF sequence exhausted."
        elif self.mode == IvrMode.GUIDED:
            if guided_digit is not None:
                digit = str(guided_digit)
                reason = guided_reason or "Operator-guided DTMF digit."
            else:
                reason = "Waiting for operator-guided DTMF digit."
        else:
            digit, reason = self._infer_digit(prompt)
            if digit is None and not is_retry:
                self._retries_used += 1
                if self._retries_used > self.max_retries:
                    return IvrDecision(
                        digit=None,
                        reason=(
                            f"Max IVR retries exceeded ({self.max_retries}); "
                            "unrecognized menu."
                        ),
                        escalated=True,
                    )
                attempt = self._retries_used

        if digit is None:
            return IvrDecision(digit=None, reason=reason, escalated=False)

        step = IvrStep(
            prompt=prompt.strip(),
            digit_sent=digit,
            reason=reason,
            timestamp_ms=timestamp_ms,
            attempt=attempt,
        )
        self.path.append(step)
        return IvrDecision(digit=digit, reason=reason, step=step)

    def record_manual_digit(
        self,
        digit: str,
        *,
        prompt: str = "",
        reason: str = "Manual send_dtmf tool call",
        timestamp_ms: int = 0,
    ) -> IvrStep:
        """Append a manual DTMF input (e.g. from MCP `send_dtmf`) to `path`."""
        step = IvrStep(
            prompt=prompt,
            digit_sent=str(digit),
            reason=reason,
            timestamp_ms=timestamp_ms,
            attempt=max(1, self._retries_used + 1),
        )
        self.path.append(step)
        return step
