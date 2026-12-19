"""In-memory state store for MCP server call sessions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from voice_inquiry_mcp.ivr import IvrNavigator
from voice_inquiry_mcp.models import CallResult, IvrStep, TranscriptTurn, WhisperItem
from voice_inquiry_mcp.safety import PreDialGuard
from voice_inquiry_mcp.whisper import WhisperManager

_DTMF_DIGIT_RE = re.compile(r"^[0-9*#]$")


@dataclass
class CallRegistry:
    guard: PreDialGuard = field(default_factory=PreDialGuard)
    whispers: WhisperManager = field(default_factory=WhisperManager)
    calls: dict[str, CallResult] = field(default_factory=dict)
    navigators: dict[str, IvrNavigator] = field(default_factory=dict)
    cancelled: set[str] = field(default_factory=set)

    def _require_active_call(self, call_id: str) -> CallResult:
        call = self.calls.get(call_id)
        if call is None:
            raise KeyError(f"Unknown call_id: {call_id}")
        if call_id in self.cancelled:
            raise ValueError(f"Call already cancelled: {call_id}")
        return call

    def save_call(self, result: CallResult) -> CallResult:
        self.calls[result.call_id] = result
        return result

    def get_call(self, call_id: str) -> CallResult | None:
        return self.calls.get(call_id)

    def append_dtmf(self, call_id: str, digit: str, reason: str = "Manual send_dtmf") -> IvrStep:
        clean_digit = str(digit).strip()
        if not _DTMF_DIGIT_RE.match(clean_digit):
            raise ValueError(
                f"Invalid DTMF digit '{digit}': must be a single character in [0-9*#]."
            )
        call = self._require_active_call(call_id)
        nav = self.navigators.setdefault(call_id, IvrNavigator())
        step = nav.record_manual_digit(clean_digit, reason=reason)
        call.ivr_path.append(step)
        call.transcript.append(
            TranscriptTurn(
                speaker="system",
                text=f"[DTMF] manual digit '{clean_digit}' ({reason})",
                lang=call.lang,
            )
        )
        return step

    def queue_whisper(self, call_id: str, instruction: str) -> WhisperItem:
        call = self._require_active_call(call_id)
        item = self.whispers.queue(call_id, instruction)
        call.whisper_queue.append(item.model_copy())
        return item

    def cancel(self, call_id: str) -> bool:
        self.cancelled.add(call_id)
        call = self.calls.get(call_id)
        if call is not None and not call.error:
            call.error = "Cancelled by operator via cancel_call."
            return True
        return call is not None
