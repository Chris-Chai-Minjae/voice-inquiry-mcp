"""Redaction helpers shared by logs and the stock classifier."""

from __future__ import annotations

import re
from typing import Any

_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_PHONE_CANDIDATE_RE = re.compile(
    r"[+＋]?[(（]?[0-9０-９][0-9０-９\s().\-－−．（）]{5,}[0-9０-９]"
)


def redact_numbers(value: Any, *, max_chars: int | None = 1200) -> str:
    """Mask phone-like number runs and cap the result length."""

    def _mask(match: re.Match[str]) -> str:
        candidate = match.group(0)
        digits = re.sub(r"\D", "", candidate.translate(_FULLWIDTH_DIGITS))
        return "<number>" if len(digits) >= 7 else candidate

    redacted = _PHONE_CANDIDATE_RE.sub(_mask, str(value or ""))
    if max_chars is None:
        return redacted
    return redacted[:max_chars]
