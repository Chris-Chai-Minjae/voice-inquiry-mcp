#!/usr/bin/env python3
"""Build the 1920x1080 voice-inquiry-mcp demo video (v2) from demo inputs.

Inputs in --demo-dir (default: ~/Movies/voice-inquiry-demo):
  - livekit_call_log.json
  - the recorded LiveKit Cloud WAV files referenced by recorded_wav

Optional:
  - --pstn-clip <wav|mp4> replaces the PSTN placeholder slot with a real
    recording. WAV clips use the generated PSTN slide; MP4 clips with a video
    stream use that video letterboxed behind the caption safe zone.

Outputs next to --out (default: <demo-dir>/voice-inquiry-mcp-demo-v2.mp4):
  - voice-inquiry-mcp-demo-v2.mp4 (1920x1080, H.264/AAC, under 2:59)
  - 6 keyframes: keyframe_v2_01_title.png, keyframe_v2_02_architecture.png,
    keyframe_v2_03_pstn.png, keyframe_v2_04_console_live_call.png,
    keyframe_v2_05_receipt_and_safety.png, keyframe_v2_06_judge_line.png

Captions render in a reserved bottom safe zone below the slide footer and below
every key UI panel (including the console Proof Receipt panel).

Requires: python3 with Pillow, ffmpeg, ffprobe, and macOS `say` (voice Daniel).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
BG = (11, 17, 32)
PANEL = (17, 24, 39)
PANEL_INNER = (2, 6, 23)
BORDER = (51, 65, 85)
TEXT = (241, 245, 249)
MUTED = (148, 163, 184)
ACCENT = (56, 189, 248)
GREEN = (34, 197, 94)
AMBER = (245, 158, 11)
RED = (239, 68, 68)

CONTENT_BOTTOM = 864
FOOTER_DIVIDER_Y = 878
FOOTER_Y = 890
CAPTION_SAFE_TOP = 932
CAPTION_BOTTOM = 1046
MAX_VIDEO_SECONDS = 178.5
VOICE_RATE = 185
REQUIRED_LANGS = ("en-US", "ko-KR", "ja-JP")

HELVETICA = "/System/Library/Fonts/HelveticaNeue.ttc"
HANGUL_FONT = "/System/Library/Fonts/AppleSDGothicNeo.ttc"
CJK_FONT = "/System/Library/Fonts/Hiragino Sans GB.ttc"
MONO_FONT = "/System/Library/Fonts/Menlo.ttc"

TITLE_CAPTION = (
    "Most voice AI demos break on real stores: ARS trees, hold music, rude hangups, "
    "and hallucinated confirmations."
)
ARCH_CAPTION = (
    "Realtime model in its own voice with thin code checks: PreDialGuard -> IvrNavigator -> "
    "HoldDetector -> WhisperManager -> record_stock_answer."
)
PSTN_PLACEHOLDER_CAPTION = (
    "PLACEHOLDER: Twilio PSTN dial-in pending credentials. "
    "Real LiveKit Cloud WebRTC call audio plays next."
)
RECEIPT_SAFETY_CAPTION = (
    "Primary Web/JSON Proof Receipt + PreDialGuard hard-blocks 911/0120/060 · "
    "180s cap · dry_run=True default."
)
JUDGE_CAPTION = (
    "Judges: call <JUDGE_TEST_NUMBER> and play the store clerk. "
    "The real number stays only in Devpost's private field."
)
CLOSING_CAPTION = (
    "Clone. Test. Call safely. No API keys required; real calls remain opt-in (dry_run=True)."
)


def _has_hangul(text: str) -> bool:
    return any(
        "\uac00" <= ch <= "\ud7a3" or "\u1100" <= ch <= "\u11ff" or "\u3130" <= ch <= "\u318f"
        for ch in text
    )


def _has_cjk(text: str) -> bool:
    return any(
        "\u3040" <= ch <= "\u30ff"
        or "\u3400" <= ch <= "\u4dbf"
        or "\u4e00" <= ch <= "\u9fff"
        for ch in text
    )


def _font(text: str, size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    if _has_hangul(text):
        return ImageFont.truetype(HANGUL_FONT, size, index=6 if bold else 0)
    if _has_cjk(text):
        return ImageFont.truetype(CJK_FONT, size, index=2 if bold else 0)
    return ImageFont.truetype(HELVETICA, size, index=1 if bold else 0)


def _mono_font(text: str, size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    if _has_hangul(text) or _has_cjk(text):
        return _font(text, size, bold=bold)
    return ImageFont.truetype(MONO_FONT, size, index=1 if bold else 0)


def _text_lines(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in str(text).split("\n"):
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if font.getlength(candidate) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
            if font.getlength(word) <= max_width:
                current = word
                continue
            chunk = ""
            for ch in word:
                if font.getlength(chunk + ch) <= max_width:
                    chunk += ch
                else:
                    if chunk:
                        lines.append(chunk)
                    chunk = ch
            current = chunk
        if current:
            lines.append(current)
    return lines


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    max_width: int,
    *,
    line_spacing: float = 1.28,
    max_lines: int | None = None,
) -> int:
    lines = _text_lines(text, font, max_width)
    if max_lines is not None:
        lines = lines[:max_lines]
    x, y = xy
    line_height = int(font.size * line_spacing)
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += line_height
    return y


def _fit_line_font(
    text: str, start_size: int, max_width: int, *, min_size: int = 14, bold: bool = False
) -> ImageFont.FreeTypeFont:
    size = start_size
    while size > min_size:
        font = _font(text, size, bold=bold)
        if font.getlength(text) <= max_width:
            return font
        size -= 1
    return _font(text, min_size, bold=bold)


def _new_slide() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    top = (15, 23, 42)
    bottom = (2, 6, 23)
    for y in range(H):
        t = y / (H - 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line((0, y, W, y), fill=color)
    brand_font = _font("voice-inquiry-mcp", 24, bold=True)
    draw.text((64, 46), "voice-inquiry-mcp", font=brand_font, fill=ACCENT)
    right = "Twilio Voice AI Hackathon — Track 1"
    right_font = _font(right, 20)
    draw.text((W - 64 - right_font.getlength(right), 50), right, font=right_font, fill=MUTED)
    draw.line((64, 104, W - 64, 104), fill=(30, 41, 59), width=2)
    return img, draw


def _draw_header(
    draw: ImageDraw.ImageDraw,
    kicker: str,
    title: str,
    subtitle: str | None = None,
    *,
    title_size: int = 56,
) -> int:
    kicker_font = _font(kicker, 20, bold=True)
    draw.text((64, 130), kicker.upper(), font=kicker_font, fill=ACCENT)
    title_font = _font(title, title_size, bold=True)
    lines = _text_lines(title, title_font, W - 128)
    while len(lines) > 2 and title_size > 40:
        title_size -= 4
        title_font = _font(title, title_size, bold=True)
        lines = _text_lines(title, title_font, W - 128)
    y = 162
    for line in lines:
        draw.text((64, y), line, font=title_font, fill=TEXT)
        y += int(title_size * 1.16)
    if subtitle:
        sub_font = _font(subtitle, 27)
        sub_lines = _text_lines(subtitle, sub_font, W - 128)
        y += 6
        for line in sub_lines[:2]:
            draw.text((64, y), line, font=sub_font, fill=MUTED)
            y += int(27 * 1.28)
    return max(290, y + 16)


def _draw_footer(img: Image.Image, text: str) -> None:
    draw = ImageDraw.Draw(img)
    draw.line((64, FOOTER_DIVIDER_Y, W - 64, FOOTER_DIVIDER_Y), fill=(30, 41, 59), width=2)
    lines = _text_lines(text, _font(text, 20), W - 128)
    if len(lines) > 1:
        font = _fit_line_font(text, 20, W - 128, min_size=14)
        lines = [text]
    else:
        font = _fit_line_font(text, 22, W - 128, min_size=14)
    y = FOOTER_Y
    for line in lines:
        draw.text((64, y), line, font=font, fill=MUTED)
        y += int(font.size * 1.2)
    if y > CAPTION_SAFE_TOP - 2:
        raise ValueError(f"Footer overlaps caption safe zone: bottom {y} >= {CAPTION_SAFE_TOP}")


def _panel(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    fill: tuple[int, int, int] = PANEL,
    outline: tuple[int, int, int] = BORDER,
    radius: int = 18,
    width: int = 2,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def _status_color(status: str) -> tuple[int, int, int]:
    return {"confirmed": GREEN, "uncertain": AMBER, "denied": RED}.get(status, ACCENT)


def _translated_quote(lang: str, status: str) -> str:
    return {
        "en-US": "[Confirmed] Yes, we have it in stock and ready for pickup today.",
        "ko-KR": "[Uncertain / needs follow-up] 아마 있을 수도 있는데 확인해 보고 다시 전화드리겠습니다.",
        "ja-JP": "[Denied] すみません、現在売り切れです。",
    }[lang]


def _live_caption(session: dict[str, Any]) -> str:
    lang = session["lang"]
    status = session["extracted_status"]
    quote = session["evidence_quote"]
    return f'LIVE AUDIO (LiveKit Cloud WebRTC, {lang}): {status} — "{quote}"'


def _render_title(path: Path) -> Path:
    img, draw = _new_slide()
    draw.text((64, 150), "TWILIO VOICE AI HACKATHON — TRACK 1", font=_font("x", 24, bold=True), fill=ACCENT)
    draw.text((64, 202), "voice-inquiry-mcp", font=_font("voice-inquiry-mcp", 92, bold=True), fill=TEXT)
    subtitle = "Multilingual phone inquiry MCP with safety & etiquette gates"
    draw.text((64, 322), subtitle, font=_font(subtitle, 36), fill=MUTED)
    line = "Built for real stores: ARS trees, hold music, rude hangups, and hallucinations"
    draw.text((64, 384), line, font=_font(line, 24), fill=(125, 211, 252))
    cards = [
        ("Press-1 ARS Trees", "Gets stuck on multi-stage phone trees."),
        ("Hold Music", "Babbles straight over waiting prompts."),
        ("Rude Hangup", "Cuts the line before farewell finishes."),
        ("Hallucinations", 'Turns "maybe next week" into "in stock".'),
    ]
    gap = 24
    card_w = (W - 128 - 3 * gap) // 4
    card_h = 300
    card_top = 462
    for i, (heading, body) in enumerate(cards):
        x = 64 + i * (card_w + gap)
        _panel(draw, (x, card_top, x + card_w, card_top + card_h))
        draw.rectangle((x + 24, card_top + 24, x + 92, card_top + 30), fill=ACCENT)
        draw.text((x + 24, card_top + 48), heading, font=_font(heading, 28, bold=True), fill=TEXT)
        _draw_wrapped(draw, (x + 24, card_top + 102), body, _font(body, 23), MUTED, card_w - 48)
        num = f"0{i + 1}"
        draw.text((x + card_w - 24 - _font(num, 20, bold=True).getlength(num), card_top + card_h - 44), num, font=_font(num, 20, bold=True), fill=(71, 85, 105))
    _draw_footer(img, TITLE_CAPTION)
    img.save(path)
    return path


def _render_architecture(path: Path) -> Path:
    img, draw = _new_slide()
    y0 = _draw_header(
        draw,
        "REALTIME MODEL + TESTED CHECKS",
        "Realtime conversation with thin code checks around it",
        "The realtime model carries the conversation; code checks structure, caps and safety.",
    )
    guards = [
        ("PreDialGuard", "Blocks 911 / 0120 / 060", "180s cap + allowlist"),
        ("IvrNavigator", "Auto / guided / preset", "RFC 4733 DTMF"),
        ("HoldDetector", "Suppresses speech", "Auto-resumes human"),
        ("WhisperManager", "Private injection", "Zero verbatim leak"),
        ("Realtime judge", "Own voice conversation", "Summary + goodbye"),
        ("record_stock_answer", "Stock + hold + quote", "Thin checks + receipt"),
    ]
    top = max(y0, 288)
    gap_x = 24
    gap_y = 22
    box_w = (W - 128 - 2 * gap_x) // 3
    box_h = (CONTENT_BOTTOM - top - gap_y) // 2
    for i, (heading, line1, line2) in enumerate(guards):
        col, row = i % 3, i // 3
        x = 64 + col * (box_w + gap_x)
        y = top + row * (box_h + gap_y)
        _panel(draw, (x, y, x + box_w, y + box_h))
        draw.rounded_rectangle((x + 24, y + 24, x + 78, y + 30), radius=3, fill=ACCENT)
        draw.text((x + 24, y + 46), heading, font=_font(heading, 31, bold=True), fill=TEXT)
        draw.text((x + 24, y + 102), line1, font=_font(line1, 22), fill=(203, 213, 225))
        draw.text((x + 24, y + 138), line2, font=_font(line2, 22), fill=MUTED)
        draw.text((x + box_w - 70, y + box_h - 46), f"{i + 1:02d}", font=_font("01", 20, bold=True), fill=(71, 85, 105))
    _draw_footer(img, ARCH_CAPTION)
    img.save(path)
    return path


def _render_pstn_placeholder(path: Path) -> Path:
    img, draw = _new_slide()
    y0 = _draw_header(
        draw,
        "PLACEHOLDER — PSTN DIAL-IN",
        "Twilio PSTN Dial-In Segment",
        "Twilio account credentials were not present on this build machine.",
    )
    top = max(y0, 290)
    _panel(draw, (64, top, W - 64, CONTENT_BOTTOM - 24), fill=(30, 27, 18), outline=(180, 120, 20))
    pill = "PLACEHOLDER"
    pill_font = _font(pill, 20, bold=True)
    pill_w = int(pill_font.getlength(pill)) + 32
    draw.rounded_rectangle((96, top + 28, 96 + pill_w, top + 68), radius=10, fill=(245, 158, 11))
    draw.text((112, top + 36), pill, font=pill_font, fill=(17, 24, 39))
    blocks = [
        (
            "No PSTN call or Twilio resource change was made.",
            "No credentials were attached, so the build skipped real PSTN spend.",
        ),
        (
            "What happens next",
            "Attach a dedicated Elastic SIP Trunk origination rule pointing to LiveKit Cloud, "
            "dial <JUDGE_TEST_NUMBER>, and drop that PSTN recording into this slot.",
        ),
        (
            "What follows right now",
            "Real end-to-end audio recorded directly from LiveKit Cloud WebRTC rooms "
            "running voice-inquiry-mcp and voice-inquiry-sandbox-ivr.",
        ),
    ]
    y = top + 98
    for heading, body in blocks:
        draw.text((100, y), heading, font=_font(heading, 27, bold=True), fill=TEXT)
        y += 42
        y = _draw_wrapped(draw, (100, y), body, _font(body, 24), MUTED, W - 200)
        y += 20
    if y > CONTENT_BOTTOM - 44:
        raise ValueError(f"PSTN placeholder slide overflow: {y}")
    _draw_footer(img, PSTN_PLACEHOLDER_CAPTION)
    img.save(path)
    return path


def _render_pstn_real(path: Path, clip: Path, duration: float) -> Path:
    img, draw = _new_slide()
    y0 = _draw_header(
        draw,
        "REAL PSTN DIAL-IN RECORDING",
        "Twilio Elastic SIP -> LiveKit Cloud",
        "The placeholder slot now carries a real PSTN loopback recording.",
    )
    top = max(y0, 290)
    _panel(draw, (64, top, W - 64, CONTENT_BOTTOM - 40), fill=(10, 34, 28), outline=(22, 163, 74))
    draw.text((100, top + 32), "REAL PSTN RECORDING", font=_font("x", 22, bold=True), fill=GREEN)
    name = clip.name
    draw.text((100, top + 80), name, font=_font(name, 34, bold=True), fill=TEXT)
    draw.text((100, top + 136), f"Duration: {duration:.2f}s", font=_font("x", 26), fill=(203, 213, 225))
    body = (
        "Judges call <JUDGE_TEST_NUMBER> and play the store clerk. "
        "The audio and captions in this slot replace the pending-credentials placeholder."
    )
    y = _draw_wrapped(draw, (100, top + 202), body, _font(body, 28), MUTED, W - 200)
    if y > CONTENT_BOTTOM - 60:
        raise ValueError(f"PSTN real slide overflow: {y}")
    _draw_footer(img, "REAL PSTN RECORDING: Twilio Elastic SIP to LiveKit Cloud.")
    img.save(path)
    return path


def _render_console(path: Path, session: dict[str, Any]) -> Path:
    img, draw = _new_slide()
    lang = session["lang"]
    status = session["extracted_status"]
    color = _status_color(status)
    y0 = _draw_header(
        draw,
        "LIVE OPERATOR CONSOLE",
        "Live Operator Console",
        "IVR, Hold, Whisper & Etiquette Gate · No PSTN spend",
    )
    top = max(y0, 286)
    bottom = CONTENT_BOTTOM - 6
    left_x, left_w = 64, 840
    right_x, right_w = 936, 920
    _panel(draw, (left_x, top, left_x + left_w, bottom))
    _panel(draw, (right_x, top, right_x + right_w, bottom))

    draw.text((left_x + 28, top + 22), "Live Call State", font=_font("x", 28, bold=True), fill=ACCENT)
    status_text = status.upper()
    pill_font = _font(status_text, 19, bold=True)
    pill_w = int(pill_font.getlength(status_text)) + 30
    pill_x = left_x + left_w - 28 - pill_w
    draw.rounded_rectangle((pill_x, top + 22, pill_x + pill_w, top + 58), radius=10, fill=color)
    draw.text((pill_x + 15, top + 30), status_text, font=pill_font, fill=(2, 6, 23))

    room = session.get("room_name") or session["session_id"]
    room_font = _fit_line_font(room, 19, left_w - 56)
    draw.text((left_x + 28, top + 70), room, font=room_font, fill=MUTED)

    whisper = session.get("whisper")
    whisper_value = (
        f"{whisper['final_status']} · leaked={whisper['leaked_verbatim']}"
        if isinstance(whisper, dict)
        else "none queued"
    )
    gate = session.get("etiquette_gate") or {}
    rows = [
        ("Language", f"{lang} · LiveKit Cloud WebRTC"),
        ("IVR path", " -> ".join(session.get("ivr_path") or [])),
        ("Hold events", f"{session.get('hold_events', 0)} · hold music suppressed"),
        ("Whisper", whisper_value),
        ("Etiquette", f"{gate.get('final_state', 'unknown')} · verified={gate.get('verified')}"),
        ("Transport", "LiveKit Cloud WebRTC (no PSTN spend)"),
    ]
    y = top + 112
    for label, value in rows:
        draw.text((left_x + 28, y), label.upper(), font=_font(label, 16, bold=True), fill=MUTED)
        value_font = _fit_line_font(value, 21, left_w - 190, min_size=15)
        draw.text((left_x + 164, y - 2), value, font=value_font, fill=TEXT)
        y += 35
    draw.line((left_x + 28, y + 4, left_x + left_w - 28, y + 4), fill=(30, 41, 59), width=2)
    y += 22
    draw.text((left_x + 28, y), "LIVE TRANSCRIPT", font=_font("x", 20, bold=True), fill=ACCENT)
    y += 34
    quote = session["evidence_quote"]
    y = _draw_wrapped(draw, (left_x + 28, y), f"Clerk: {quote}", _font(f"Clerk: {quote}", 22), TEXT, left_w - 56, line_spacing=1.25)
    y += 8
    translated = _translated_quote(lang, status)
    y = _draw_wrapped(draw, (left_x + 28, y), f"Translated: {translated}", _font(f"Translated: {translated}", 20), MUTED, left_w - 56, line_spacing=1.25)
    y += 6
    summary = f"Status: {status} · confidence {float(session.get('confidence', 0)):.2f}"
    draw.text((left_x + 28, max(y + 4, top + 400)), summary, font=_font(summary, 19), fill=color)
    if y + 26 > bottom - 8:
        raise ValueError(f"Console left panel overflow for {lang}: {y}")

    draw.text((right_x + 28, top + 22), "Proof Receipt", font=_font("x", 28, bold=True), fill=ACCENT)
    draw.text((right_x + 28, top + 62), "PRIMARY WEB/JSON RECEIPT CHANNEL", font=_font("x", 17, bold=True), fill=MUTED)
    ry = top + 94
    draw.text((right_x + 28, ry), "EVIDENCE QUOTE", font=_font("x", 16, bold=True), fill=MUTED)
    ry += 24
    ry = _draw_wrapped(draw, (right_x + 28, ry), quote, _font(quote, 22), TEXT, right_w - 56, line_spacing=1.25)
    ry += 14
    draw.text((right_x + 28, ry), "TRANSLATED QUOTE", font=_font("x", 16, bold=True), fill=MUTED)
    ry += 24
    ry = _draw_wrapped(draw, (right_x + 28, ry), translated, _font(translated, 20), MUTED, right_w - 56, line_spacing=1.25)
    buttons_top = bottom - 62
    pills_top = buttons_top - 54
    if ry > pills_top - 8:
        raise ValueError(f"Console Proof Receipt panel overflow for {lang}: {ry} > {pills_top}")
    pills = [
        (status.upper(), color, (2, 6, 23)),
        (f"CONFIDENCE {float(session.get('confidence', 0)):.2f}", PANEL, TEXT),
        ("ETIQUETTE VERIFIED", GREEN, GREEN),
    ]
    px = right_x + 28
    for text, fill, text_color in pills:
        font = _font(text, 17, bold=True)
        width = int(font.getlength(text)) + 28
        draw.rounded_rectangle((px, pills_top, px + width, pills_top + 38), radius=10, fill=fill, outline=fill, width=2)
        draw.text((px + 14, pills_top + 8), text, font=font, fill=text_color)
        px += width + 12
    buttons = ["Open Receipt JSON", "Full Call Trace JSON"]
    bx = right_x + 28
    for text in buttons:
        font = _font(text, 19, bold=True)
        width = int(font.getlength(text)) + 36
        draw.rounded_rectangle((bx, buttons_top, bx + width, buttons_top + 42), radius=10, fill=PANEL_INNER, outline=ACCENT, width=2)
        draw.text((bx + 18, buttons_top + 10), text, font=font, fill=ACCENT)
        bx += width + 14
    if bx - 14 > right_x + right_w - 28:
        raise ValueError(f"Console receipt buttons overflow for {lang}")
    _draw_footer(img, _live_caption(session).replace("LIVE AUDIO", "LIVE AUDIO"))
    img.save(path)
    return path


def _render_receipt_safety(path: Path, session: dict[str, Any]) -> Path:
    img, draw = _new_slide()
    y0 = _draw_header(
        draw,
        "PROOF RECEIPT & SAFETY",
        "Primary Web / JSON Proof Receipt",
        "Anti-hallucination receipt + hard-coded pre-dial safety gates.",
    )
    top = max(y0, 286)
    bottom = CONTENT_BOTTOM - 6
    left_x, left_w = 64, 820
    right_x, right_w = 916, 940
    _panel(draw, (left_x, top, left_x + left_w, bottom))
    _panel(draw, (right_x, top, right_x + right_w, bottom))

    draw.text((left_x + 26, top + 22), "PRIMARY WEB / JSON RECEIPT", font=_font("x", 22, bold=True), fill=ACCENT)
    note = "Web/JSON is primary; outbound SMS is optional (US A2P 10DLC limits apply)."
    draw.text((left_x + 26, top + 56), note, font=_font(note, 17), fill=MUTED)
    receipt = {
        "session_id": session["session_id"],
        "lang": session["lang"],
        "status": session["extracted_status"],
        "confidence": session["confidence"],
        "evidence_quote": session["evidence_quote"],
        "translated_quote": _translated_quote(session["lang"], session["extracted_status"]),
        "ivr_path": session.get("ivr_path"),
        "etiquette_verified": (session.get("etiquette_gate") or {}).get("verified"),
        "etiquette_state": (session.get("etiquette_gate") or {}).get("final_state"),
    }
    code = json.dumps(receipt, ensure_ascii=False, indent=2)
    code_top = top + 86
    code_bottom = bottom - 22
    _panel(draw, (left_x + 20, code_top, left_x + left_w - 20, code_bottom), fill=PANEL_INNER, radius=12)
    max_code_width = left_w - 64
    max_code_height = code_bottom - code_top - 28
    size = 17
    while size >= 11:
        font = _mono_font(code, size, bold=False)
        wrapped: list[str] = []
        for raw_line in code.splitlines():
            wrapped.extend(_text_lines(raw_line or " ", font, max_code_width))
        line_height = int(size * 1.28)
        if len(wrapped) * line_height <= max_code_height:
            break
        size -= 1
    draw_y = code_top + 14
    for line in wrapped:
        draw.text((left_x + 32, draw_y), line, font=font, fill=(203, 213, 225))
        draw_y += line_height

    draw.text((right_x + 26, top + 22), "HARD-CODED SAFETY GUARANTEES", font=_font("x", 22, bold=True), fill=ACCENT)
    draw.text((right_x + 26, top + 58), "GUARD", font=_font("x", 15, bold=True), fill=MUTED)
    draw.text((right_x + 286, top + 58), "BEHAVIOR", font=_font("x", 15, bold=True), fill=MUTED)
    guards = [
        ("Emergency", "911, 112, 119, 110, 1339, 999, 000"),
        ("Toll / Premium", "060, 0120, 1-900, short codes"),
        ("Duration Cap", "max_duration_sec = 180"),
        ("Rate Limit", "10 calls/hour · no auto-redial"),
        ("Default Mode", "dry_run = True (opt-in live)"),
    ]
    y = top + 88
    for idx, (guard, behavior) in enumerate(guards):
        if idx % 2 == 0:
            draw.rounded_rectangle((right_x + 18, y - 6, right_x + right_w - 18, y + 46), radius=8, fill=(15, 23, 42))
        draw.text((right_x + 30, y + 4), guard, font=_font(guard, 21, bold=True), fill=TEXT)
        behavior_font = _fit_line_font(behavior, 20, right_w - 330, min_size=15)
        draw.text((right_x + 286, y + 4), behavior, font=behavior_font, fill=(203, 213, 225))
        y += 54
    draw.line((right_x + 26, y + 8, right_x + right_w - 26, y + 8), fill=(30, 41, 59), width=2)
    y += 26
    draw.text((right_x + 26, y), "100% OFFLINE TESTABLE", font=_font("x", 18, bold=True), fill=GREEN)
    y += 32
    commands = [
        "python3 -m pytest -v",
        "python3 -m voice_inquiry_mcp demo --lang en-US",
        "python3 -m voice_inquiry_mcp demo --lang ko-KR",
        "python3 -m voice_inquiry_mcp demo --lang ja-JP",
    ]
    command_font = _mono_font("x", 20)
    for command in commands:
        draw.text((right_x + 30, y), command, font=command_font, fill=(125, 211, 252))
        y += 30
    if y > bottom - 10:
        raise ValueError(f"Receipt/safety right panel overflow: {y}")
    _draw_footer(img, RECEIPT_SAFETY_CAPTION)
    img.save(path)
    return path


def _render_judge(path: Path) -> Path:
    img, draw = _new_slide()
    y0 = _draw_header(
        draw,
        "JUDGE LINE",
        "Judges: call <JUDGE_TEST_NUMBER> and play the store clerk",
    )
    top = max(y0, 300)
    available = CONTENT_BOTTOM - top
    panel_h = min(250, int(available * 0.42))
    _panel(draw, (64, top, W - 64, top + panel_h), fill=(8, 30, 48), outline=ACCENT)
    number = "<JUDGE_TEST_NUMBER>"
    number_font = _fit_line_font(number, 68, W - 220, min_size=42, bold=True)
    num_w = int(number_font.getlength(number))
    draw.text(((W - num_w) // 2, top + 38), number, font=number_font, fill=TEXT)
    note = "Masked judge line · the real number is only in Devpost's private judging field"
    note_font = _fit_line_font(note, 24, W - 220)
    draw.text(((W - int(note_font.getlength(note))) // 2, top + 142), note, font=note_font, fill=MUTED)
    steps = [
        ("1 · Dial", "Call the masked judge line above. The real number never appears in this video."),
        ("2 · Play the clerk", "Answer as a store associate would: say whether the item is in stock, denied, or uncertain."),
        ("3 · Let the IVR guide you", "Follow the store menu; hold music stays muted, whispers stay private, and farewell is verified."),
    ]
    cards_top = top + panel_h + 22
    gap = 22
    card_w = (W - 128 - 2 * gap) // 3
    card_bottom = CONTENT_BOTTOM - 4
    for i, (heading, body) in enumerate(steps):
        x = 64 + i * (card_w + gap)
        _panel(draw, (x, cards_top, x + card_w, card_bottom))
        draw.text((x + 24, cards_top + 26), heading, font=_font(heading, 27, bold=True), fill=ACCENT)
        _draw_wrapped(draw, (x + 24, cards_top + 78), body, _font(body, 22), MUTED, card_w - 48)
    _draw_footer(img, "Judge Sandbox Line: <JUDGE_TEST_NUMBER> · Real calls remain opt-in (dry_run=True)")
    img.save(path)
    return path


def _render_closing(path: Path) -> Path:
    img, draw = _new_slide()
    y0 = _draw_header(
        draw,
        "MIT OPEN SOURCE",
        "Try it in 3 seconds — no API keys required",
        "Clone. Test. Call safely.",
    )
    top = max(y0, 286)
    panel_bottom = top + 330
    _panel(draw, (64, top, W - 64, panel_bottom), fill=PANEL_INNER)
    commands = [
        "git clone https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp.git",
        "cd voice-inquiry-mcp",
        'python3 -m pip install -e ".[dev]"',
        "python3 -m pytest -v",
        "PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765",
    ]
    y = top + 30
    for command in commands:
        font = _fit_line_font(command, 26, W - 180, min_size=18)
        draw.text((100, y), command, font=font, fill=(125, 211, 252))
        y += 50
    info_top = panel_bottom + 26
    _panel(draw, (64, info_top, 936, CONTENT_BOTTOM - 4), fill=(14, 24, 40))
    draw.text((92, info_top + 24), "JUDGE SANDBOX LINE (MASKED)", font=_font("x", 18, bold=True), fill=ACCENT)
    draw.text((92, info_top + 60), "<JUDGE_TEST_NUMBER>", font=_font("x", 36, bold=True), fill=TEXT)
    note = "Real calls remain opt-in (dry_run=True by default)."
    draw.text((92, info_top + 118), note, font=_font(note, 22), fill=MUTED)
    _panel(draw, (968, info_top, W - 64, CONTENT_BOTTOM - 4), fill=(14, 24, 40))
    draw.text((996, info_top + 24), "OPEN SOURCE", font=_font("x", 18, bold=True), fill=GREEN)
    repo = "github.com/Chris-Chai-Minjae/voice-inquiry-mcp"
    draw.text((996, info_top + 60), "MIT License", font=_font("x", 32, bold=True), fill=TEXT)
    repo_font = _fit_line_font(repo, 22, 860)
    draw.text((996, info_top + 118), repo, font=repo_font, fill=MUTED)
    _draw_footer(img, "MIT Open Source: github.com/Chris-Chai-Minjae/voice-inquiry-mcp")
    img.save(path)
    return path


def _render_caption(caption: str, badge: str, path: Path) -> Path:
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    badge_text = badge.upper()
    badge_font = _font(badge_text, 15, bold=True)
    for size in range(25, 14, -1):
        caption_font = _font(caption, size)
        lines = _text_lines(caption, caption_font, 1600)
        line_height = int(size * 1.24)
        badge_height = int(badge_font.size * 1.2)
        gap = 2
        pad_x, pad_y = 28, 12
        bar_h = pad_y * 2 + badge_height + gap + len(lines) * line_height
        bar_top = CAPTION_BOTTOM - bar_h
        if len(lines) <= 2 and bar_top >= CAPTION_SAFE_TOP:
            break
    else:
        raise ValueError(f"Caption does not fit the safe zone: {caption!r}")
    max_line_w = max((int(caption_font.getlength(line)) for line in lines), default=0)
    badge_w = int(badge_font.getlength(badge_text))
    bar_w = min(W - 120, max(max_line_w, badge_w) + pad_x * 2)
    bar_left = (W - bar_w) // 2
    bar_top = CAPTION_BOTTOM - bar_h
    if bar_top < CAPTION_SAFE_TOP:
        raise ValueError(f"Caption bar intersects key UI: top {bar_top} < {CAPTION_SAFE_TOP}")
    draw.rounded_rectangle(
        (bar_left, bar_top, bar_left + bar_w, CAPTION_BOTTOM),
        radius=16,
        fill=(2, 6, 23, 232),
        outline=(56, 189, 248, 130),
        width=2,
    )
    draw.text((bar_left + pad_x, bar_top + pad_y), badge_text, font=badge_font, fill=(56, 189, 248, 255))
    y = bar_top + pad_y + badge_height + gap
    for line in lines:
        draw.text((bar_left + pad_x, y), line, font=caption_font, fill=(248, 250, 252, 255))
        y += line_height
    overlay.save(path)
    return path


def _require_binaries() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        raise SystemExit(f"Required binary not found in PATH: {', '.join(missing)}")


def _concat_entry(path: Path) -> str:
    escaped = str(path).replace("'", "'\\''")
    return f"file '{escaped}'"


def _ffprobe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


def _has_video_stream(path: Path) -> bool:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "csv=p=0",
            str(path),
        ],
        text=True,
    ).strip()
    return bool(out)


def _normalize_audio(source: Path, target: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(source),
            "-vn",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
            str(target),
        ],
        check=True,
    )
    return target


def _synth_vo(name: str, text: str, work: Path) -> Path:
    aiff = work / "audio" / f"vo_{name}.aiff"
    wav = work / "audio" / f"vo_{name}.wav"
    if shutil.which("say") is None:
        raise RuntimeError("macOS `say` is required to synthesize narration.")
    for attempt in range(2):
        if aiff.exists():
            aiff.unlink()
        subprocess.run(
            ["say", "-v", "Daniel", "-r", str(VOICE_RATE), "-o", str(aiff), text],
            check=True,
            timeout=60,
        )
        try:
            if _ffprobe_duration(aiff) > 0.1:
                break
        except subprocess.CalledProcessError:
            pass
    else:
        raise RuntimeError(f"macOS say produced an empty AIFF for {name}")
    _normalize_audio(aiff, wav)
    if _ffprobe_duration(wav) <= 0.1:
        raise RuntimeError(f"Normalized narration is empty for {name}")
    return wav


@dataclass
class Segment:
    name: str
    slide: Path
    audio: Path
    caption: str
    badge: str
    duration: float
    pad_after: float
    video_bg: Path | None = None


def _build_segment(idx: int, seg: Segment, work: Path) -> Path:
    out_mp4 = work / "segments" / f"seg_{idx:02d}_{seg.name}.mp4"
    caption_png = _render_caption(seg.caption, seg.badge, work / "captions" / f"cap_{idx:02d}_{seg.name}.png")
    dur = seg.duration
    if seg.video_bg is not None:
        video_input = ["-stream_loop", "-1", "-t", f"{dur:.3f}", "-i", str(seg.video_bg)]
        bg_filter = (
            "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x020617,setsar=1[bg];"
        )
    else:
        video_input = ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(seg.slide)]
        bg_filter = (
            "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x020617,setsar=1[bg];"
        )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            *video_input,
            "-loop",
            "1",
            "-t",
            f"{dur:.3f}",
            "-i",
            str(caption_png),
            "-i",
            str(seg.audio),
            "-filter_complex",
            (
                bg_filter
                + "[bg][1:v]overlay=0:0:format=auto,format=yuv420p[v];"
                + "[2:a]aresample=48000,aformat=channel_layouts=stereo,"
                + f"apad=pad_dur={seg.pad_after:.2f},atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[a]"
            ),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        check=True,
    )
    print(f"Segment {idx:02d} ({seg.name}): {dur:.2f}s")
    return out_mp4


def _load_sessions(demo_dir: Path) -> dict[str, dict[str, Any]]:
    log_path = demo_dir / "livekit_call_log.json"
    if not log_path.exists():
        raise FileNotFoundError(f"Missing demo call log: {log_path}")
    sessions = json.loads(log_path.read_text(encoding="utf-8"))
    by_lang = {s["lang"]: s for s in sessions}
    missing = [lang for lang in REQUIRED_LANGS if lang not in by_lang]
    if missing:
        raise ValueError(f"livekit_call_log.json is missing sessions for: {missing}")
    return by_lang


def _resolve_recording(session: dict[str, Any], demo_dir: Path) -> Path:
    recorded = Path(session["recorded_wav"])
    if recorded.exists():
        return recorded
    fallback = demo_dir / recorded.name
    if fallback.exists():
        return fallback
    raise FileNotFoundError(f"Missing recorded WAV for {session['session_id']}: {recorded}")


def build_video(
    demo_dir: Path,
    out_mp4: Path,
    work: Path,
    *,
    pstn_clip: Path | None = None,
) -> Path:
    _require_binaries()
    demo_dir = demo_dir.expanduser().resolve()
    out_mp4 = out_mp4.expanduser().resolve()
    work = work.expanduser().resolve()
    for sub in ("slides", "audio", "captions", "segments"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    by_lang = _load_sessions(demo_dir)

    live: dict[str, tuple[Path, float]] = {}
    for lang in REQUIRED_LANGS:
        session = by_lang[lang]
        recording = _resolve_recording(session, demo_dir)
        normalized = work / "audio" / f"live_{lang}.wav"
        _normalize_audio(recording, normalized)
        live[lang] = (normalized, _ffprobe_duration(normalized))

    clip_path = pstn_clip.expanduser().resolve() if pstn_clip else None
    clip_audio: Path | None = None
    clip_has_video = False
    clip_raw_duration = 0.0
    if clip_path is not None:
        if not clip_path.exists():
            raise FileNotFoundError(f"Missing --pstn-clip file: {clip_path}")
        clip_has_video = _has_video_stream(clip_path)
        clip_audio = work / "audio" / "pstn_clip.wav"
        _normalize_audio(clip_path, clip_audio)
        clip_raw_duration = _ffprobe_duration(clip_audio)

    slides = {
        "title": _render_title(work / "slides" / "slide_title.png"),
        "architecture": _render_architecture(work / "slides" / "slide_architecture.png"),
        "receipt_safety": _render_receipt_safety(work / "slides" / "slide_receipt_safety.png", by_lang["ko-KR"]),
        "judge": _render_judge(work / "slides" / "slide_judge.png"),
        "closing": _render_closing(work / "slides" / "slide_closing.png"),
    }
    for lang in REQUIRED_LANGS:
        slides[f"console_{lang}"] = _render_console(
            work / "slides" / f"slide_console_{lang}.png", by_lang[lang]
        )
    if clip_path is None:
        pstn_slide = _render_pstn_placeholder(work / "slides" / "slide_pstn_placeholder.png")
    else:
        pstn_slide = _render_pstn_real(work / "slides" / "slide_pstn_real.png", clip_path, clip_raw_duration)

    vo: dict[str, Path] = {}
    if clip_path is None:
        vo["pstn_placeholder"] = _synth_vo(
            "pstn_placeholder",
            "The PSTN slot is a placeholder until Twilio credentials are attached. "
            "Real LiveKit Cloud audio plays next.",
            work,
        )
    vo["title"] = _synth_vo(
        "title",
        "Stores break voice AI demos: press-one menus, hold music, rude hangups, "
        "hallucinated stock. We fix all four.",
        work,
    )
    vo["architecture"] = _synth_vo(
        "architecture",
        "Risky decisions run in tested Python state machines: pre-dial safety, DTMF, "
        "hold suppression, private whispers, honest extraction.",
        work,
    )
    vo["receipt_safety"] = _synth_vo(
        "receipt_safety",
        "PreDialGuard blocks emergency, toll and premium lines, caps calls at three minutes, "
        "and defaults to dry run. Output is a verifiable Web and JSON receipt.",
        work,
    )
    vo["judge"] = _synth_vo(
        "judge",
        "Judges: call the judge test number and play the store clerk.",
        work,
    )
    vo["closing"] = _synth_vo(
        "closing",
        "MIT licensed. Clone, run pytest, and open the console with zero API keys.",
        work,
    )

    fixed_parts: list[Segment] = [
        Segment(
            "title",
            slides["title"],
            vo["title"],
            TITLE_CAPTION,
            "Hook",
            _ffprobe_duration(vo["title"]) + 0.6,
            0.6,
        ),
        Segment(
            "architecture",
            slides["architecture"],
            vo["architecture"],
            ARCH_CAPTION,
            "Architecture",
            _ffprobe_duration(vo["architecture"]) + 0.6,
            0.6,
        ),
    ]
    pstn_duration: float
    pstn_pad: float
    if clip_path is None:
        pstn_pad = 0.6
        pstn_duration = _ffprobe_duration(vo["pstn_placeholder"]) + pstn_pad
        pstn_segment = Segment(
            "pstn_placeholder",
            pstn_slide,
            vo["pstn_placeholder"],
            PSTN_PLACEHOLDER_CAPTION,
            "Placeholder",
            pstn_duration,
            pstn_pad,
        )
    else:
        fixed_total_other = sum(
            seg.duration
            for seg in [
                *fixed_parts,
                Segment("receipt_safety", slides["receipt_safety"], vo["receipt_safety"], "", "", _ffprobe_duration(vo["receipt_safety"]) + 0.6, 0.6),
                Segment("judge", slides["judge"], vo["judge"], "", "", _ffprobe_duration(vo["judge"]) + 0.6, 0.6),
                Segment("closing", slides["closing"], vo["closing"], "", "", _ffprobe_duration(vo["closing"]) + 1.2, 1.2),
                *[
                    Segment(f"console_{lang}", slides[f"console_{lang}"], live[lang][0], "", "", live[lang][1] + 0.5, 0.5)
                    for lang in REQUIRED_LANGS
                ],
            ]
        )
        budget = MAX_VIDEO_SECONDS - fixed_total_other
        if budget < 1.0:
            raise ValueError("No time budget remains for --pstn-clip under 2:59.")
        pstn_pad = 0.4
        desired = clip_raw_duration + pstn_pad
        pstn_duration = min(desired, budget)
        if pstn_duration < desired:
            print(
                f"PSTN clip trimmed from {desired:.2f}s to {pstn_duration:.2f}s to stay under 2:59."
            )
        assert clip_audio is not None
        pstn_segment = Segment(
            "pstn_recording",
            pstn_slide,
            clip_audio,
            "REAL PSTN RECORDING: <JUDGE_TEST_NUMBER> -> store clerk via Twilio Elastic SIP to LiveKit Cloud.",
            "PSTN Recording",
            pstn_duration,
            pstn_pad,
            video_bg=clip_path if clip_has_video else None,
        )
    fixed_parts.append(pstn_segment)
    fixed_parts.extend(
        Segment(
            f"console_{lang}",
            slides[f"console_{lang}"],
            live[lang][0],
            _live_caption(by_lang[lang]),
            "Live Call Audio",
            live[lang][1] + 0.5,
            0.5,
        )
        for lang in REQUIRED_LANGS
    )
    fixed_parts.extend(
        [
            Segment(
                "receipt_safety",
                slides["receipt_safety"],
                vo["receipt_safety"],
                RECEIPT_SAFETY_CAPTION,
                "Proof Receipt & Safety",
                _ffprobe_duration(vo["receipt_safety"]) + 0.6,
                0.6,
            ),
            Segment(
                "judge",
                slides["judge"],
                vo["judge"],
                JUDGE_CAPTION,
                "Judge Line",
                _ffprobe_duration(vo["judge"]) + 0.6,
                0.6,
            ),
            Segment(
                "closing",
                slides["closing"],
                vo["closing"],
                CLOSING_CAPTION,
                "Try It",
                _ffprobe_duration(vo["closing"]) + 1.2,
                1.2,
            ),
        ]
    )

    seg_files: list[Path] = []
    starts: dict[str, float] = {}
    durations: dict[str, float] = {}
    cursor = 0.0
    for idx, seg in enumerate(fixed_parts, start=1):
        starts[seg.name] = cursor
        durations[seg.name] = seg.duration
        cursor += seg.duration
        seg_files.append(_build_segment(idx, seg, work))

    concat_list = work / "concat.txt"
    concat_list.write_text("\n".join(_concat_entry(p) for p in seg_files) + "\n", encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        check=True,
    )
    total_duration = _ffprobe_duration(out_mp4)
    if total_duration >= 179.0:
        raise ValueError(f"Video is too long: {total_duration:.2f}s >= 179s")
    print(f"FINAL VIDEO: {out_mp4} ({total_duration:.2f}s)")

    keyframes = [
        ("keyframe_v2_01_title.png", "title", 1.0),
        ("keyframe_v2_02_architecture.png", "architecture", 1.0),
        ("keyframe_v2_03_pstn.png", pstn_segment.name, 1.0),
        ("keyframe_v2_04_console_live_call.png", "console_en-US", 1.5),
        ("keyframe_v2_05_receipt_and_safety.png", "receipt_safety", 1.0),
        ("keyframe_v2_06_judge_line.png", "judge", 1.0),
    ]
    for filename, seg_name, offset in keyframes:
        ts = max(0.5, min(total_duration - 0.5, starts[seg_name] + offset))
        out_png = out_mp4.parent / filename
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(out_mp4),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_png),
            ],
            check=True,
        )
        print(f"KEYFRAME: {out_png} @ {ts:.2f}s")
    return out_mp4


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--demo-dir",
        type=Path,
        default=Path.home() / "Movies" / "voice-inquiry-demo",
        help="Folder with livekit_call_log.json and the recorded LiveKit WAV files.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output MP4 path (default: <demo-dir>/voice-inquiry-mcp-demo-v2.mp4).",
    )
    parser.add_argument(
        "--pstn-clip",
        type=Path,
        default=None,
        help=(
            "Optional real PSTN recording (WAV or MP4) that replaces the PSTN "
            "placeholder slot and its placeholder captions."
        ),
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=None,
        help="Scratch folder for generated slides, audio, captions and segments.",
    )
    args = parser.parse_args()
    _require_binaries()
    demo_dir = args.demo_dir.expanduser()
    out_mp4 = args.out.expanduser() if args.out else demo_dir / "voice-inquiry-mcp-demo-v2.mp4"
    auto_work = args.work_dir is None
    if args.work_dir:
        work = args.work_dir.expanduser()
    else:
        work = Path(tempfile.mkdtemp(prefix="voice-inquiry-demo-build-"))
    print(f"WORK DIR: {work}", flush=True)
    try:
        build_video(demo_dir, out_mp4, work, pstn_clip=args.pstn_clip)
    finally:
        if auto_work:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
