"""Normalize text the way LiveKit's default TTS text transforms do.

LiveKit runs `filter_markdown` then `filter_emoji` before `tts_node`. Applying
the same normalization to configured store/item names and to both sides of the
exact-line whitelist keeps them equal even when a name contains markdown or
emoji characters.
"""

from __future__ import annotations

import re

_FLUSH_EMPHASIS_SCRIPTS = (
    r"\u0e00-\u0e7f"
    r"\u1100-\u11ff"
    r"\u3040-\u30ff"
    r"\u3130-\u318f"
    r"\u3400-\u4dbf"
    r"\u4e00-\u9fff"
    r"\uac00-\ud7af"
    r"\uf900-\ufaff"
    r"\uff66-\uff9d"
)
_INTRAWORD = rf"[^\W{_FLUSH_EMPHASIS_SCRIPTS}]"
_ASTERISK_EMPHASIS = re.compile(
    rf"(?<!{_INTRAWORD})(?<!\*)"
    r"(\*{1,3})(?!\s)"
    r"([^*\n]+?)"
    r"(?<!\s)\1"
    rf"(?!{_INTRAWORD})(?!\*)"
)
_UNDERSCORE_EMPHASIS = re.compile(r"(?<!\w)(_{1,3})(?!\s)([^_\n]+?)(?<!\s)\1(?!\w)")
_LINE_PATTERNS = [
    (re.compile(r"^#{1,6}\s+", re.MULTILINE), ""),
    (re.compile(r"^\s*[-+*]\s+", re.MULTILINE), ""),
    (re.compile(r"^\s*>\s+", re.MULTILINE), ""),
]
_FULL_LINE_PATTERNS = [
    (
        re.compile(
            r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$",
            re.MULTILINE,
        ),
        "",
    ),
]
_INLINE_PATTERNS = [
    (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (_ASTERISK_EMPHASIS, r"\2"),
    (_UNDERSCORE_EMPHASIS, r"\2"),
    (_ASTERISK_EMPHASIS, r"\2"),
    (re.compile(r"`{3,4}[\S]*"), ""),
    (re.compile(r"`([^`]+?)`"), r"\1"),
    (re.compile(r"~~(?!\s)[^~]*?(?<!\s)~~"), ""),
]
_INLINE_MARKERS = re.compile(r"[*_`~\[]")
EMOJI_PATTERN = re.compile(
    r"[\U0001F000-\U0001FBFF]"
    r"|[\U00002600-\U000026FF]"
    r"|[\U00002700-\U000027BF]"
    r"|[\U00002B00-\U00002BFF]"
    r"|[\U0000FE00-\U0000FE0F]"
    r"|\U0000200D"
    r"|\U000020E3"
    r"+",
    re.UNICODE,
)


def normalize_tts_text(text: str) -> str:
    value = str(text or "")
    if not value:
        return ""
    lines: list[str] = []
    for line in value.split("\n"):
        for pattern, replacement in _FULL_LINE_PATTERNS:
            line = pattern.sub(replacement, line)
        for pattern, replacement in _LINE_PATTERNS:
            line = pattern.sub(replacement, line)
        if _INLINE_MARKERS.search(line):
            for pattern, replacement in _INLINE_PATTERNS:
                line = pattern.sub(replacement, line)
        lines.append(line)
    normalized = "\n".join(lines)
    return EMOJI_PATTERN.sub("", normalized)
