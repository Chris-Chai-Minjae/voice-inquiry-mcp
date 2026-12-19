"""Twilio Messaging API Proof Receipt sender (dry-run by default).

All credentials and phone numbers must come from environment variables or explicit
arguments — no phone numbers are ever hardcoded.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_MAX_SMS_LENGTH = 160
HARD_MAX_SMS_LENGTH = 1600


def cap_sms_body(body: str, max_length: int = DEFAULT_MAX_SMS_LENGTH) -> str:
    """Normalize whitespace and cap an SMS Proof Receipt body to `max_length` chars."""
    limit = max(16, min(int(max_length), HARD_MAX_SMS_LENGTH))
    cleaned = " ".join((body or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3].rstrip() + "..."


@dataclass(frozen=True)
class SmsReceiptConfig:
    """Environment-driven Twilio Messaging API configuration."""

    account_sid: str = ""
    auth_token: str = ""
    from_number: str = ""
    dry_run: bool = True
    max_length: int = DEFAULT_MAX_SMS_LENGTH

    @classmethod
    def from_env(cls) -> "SmsReceiptConfig":
        raw_dry = os.getenv("VOICE_INQUIRY_DRY_RUN", "true").strip().lower()
        try:
            max_len = int(os.getenv("VOICE_INQUIRY_SMS_MAX_LEN", str(DEFAULT_MAX_SMS_LENGTH)))
        except ValueError:
            max_len = DEFAULT_MAX_SMS_LENGTH
        return cls(
            account_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
            auth_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
            from_number=os.getenv("TWILIO_FROM_NUMBER", "").strip(),
            dry_run=raw_dry not in ("0", "false", "no"),
            max_length=max(16, min(max_len, HARD_MAX_SMS_LENGTH)),
        )

    @property
    def is_configured(self) -> bool:
        return all([self.account_sid, self.auth_token, self.from_number])


@dataclass(frozen=True)
class SmsSendResult:
    sent: bool
    dry_run: bool
    to_number: str
    from_number: str
    body: str
    length: int
    sid: str | None = None
    reason: str = ""


class SmsReceiptSender:
    """Send SMS Proof Receipts via Twilio Messaging API with strict dry-run default."""

    def __init__(
        self,
        config: SmsReceiptConfig | None = None,
        *,
        client_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.config = config or SmsReceiptConfig.from_env()
        self._client_factory = client_factory

    def _validate_number(self, number: str, label: str) -> str:
        clean = (number or "").strip()
        if not clean:
            raise ValueError(
                f"SMS {label} is required (pass explicitly or set env var)."
            )
        return clean

    def build_payload(
        self,
        body: str,
        *,
        to_number: str,
        from_number: str | None = None,
        max_length: int | None = None,
    ) -> dict[str, str]:
        """Validate sender/recipient and return a length-capped Twilio message payload."""
        resolved_from = self._validate_number(
            from_number if from_number is not None else self.config.from_number,
            "from_number (TWILIO_FROM_NUMBER)",
        )
        resolved_to = self._validate_number(to_number, "to_number")
        capped = cap_sms_body(
            body,
            max_length=self.config.max_length if max_length is None else max_length,
        )
        return {
            "from_": resolved_from,
            "to": resolved_to,
            "body": capped,
        }

    def send(
        self,
        body: str,
        *,
        to_number: str,
        from_number: str | None = None,
        dry_run: bool | None = None,
        max_length: int | None = None,
    ) -> SmsSendResult:
        """Send (or dry-run preview) an SMS Proof Receipt."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        payload = self.build_payload(
            body,
            to_number=to_number,
            from_number=from_number,
            max_length=max_length,
        )
        capped_body = payload["body"]

        if effective_dry_run:
            return SmsSendResult(
                sent=False,
                dry_run=True,
                to_number=payload["to"],
                from_number=payload["from_"],
                body=capped_body,
                length=len(capped_body),
                reason="Dry-run enabled; no Twilio SMS sent.",
            )

        if not self.config.is_configured:
            raise RuntimeError(
                "Twilio SMS credentials are missing. Set TWILIO_ACCOUNT_SID, "
                "TWILIO_AUTH_TOKEN, and TWILIO_FROM_NUMBER in the environment."
            )

        client = self._create_client()
        try:
            message = client.messages.create(
                from_=payload["from_"],
                to=payload["to"],
                body=capped_body,
            )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            status = getattr(exc, "status", None)
            detail = f"code={err_code}" if err_code is not None else type(exc).__name__
            if status is not None:
                detail = f"status={status}, {detail}"
            raise RuntimeError(
                f"Twilio Messaging API request failed ({detail}); sensitive details redacted."
            ) from None
        return SmsSendResult(
            sent=True,
            dry_run=False,
            to_number=payload["to"],
            from_number=payload["from_"],
            body=capped_body,
            length=len(capped_body),
            sid=getattr(message, "sid", None),
            reason="SMS Proof Receipt sent via Twilio Messaging API.",
        )

    def _create_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory(self.config.account_sid, self.config.auth_token)
        try:
            from twilio.rest import Client  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Optional dependency 'twilio' is not installed. "
                "Install with: pip install 'voice-inquiry-mcp[twilio-livekit]'"
            ) from exc
        return Client(self.config.account_sid, self.config.auth_token)
