"""Env-driven Twilio Elastic SIP + LiveKit Voice Agent adapter scaffolding.

All credentials and phone numbers MUST come from environment variables.
Real PSTN calls are blocked unless `dry_run=False` AND the destination passes
`PreDialGuard` (including explicit allowlist enforcement).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from voice_inquiry_mcp.models import SafetyCheckResult
from voice_inquiry_mcp.safety import PreDialGuard


@dataclass(frozen=True)
class TwilioLiveKitConfig:
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    dry_run: bool = True

    @classmethod
    def from_env(cls) -> "TwilioLiveKitConfig":
        raw_dry = os.getenv("VOICE_INQUIRY_DRY_RUN", "true").strip().lower()
        return cls(
            twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
            twilio_from_number=os.getenv("TWILIO_FROM_NUMBER", "").strip(),
            livekit_url=os.getenv("LIVEKIT_URL", "").strip(),
            livekit_api_key=os.getenv("LIVEKIT_API_KEY", "").strip(),
            livekit_api_secret=os.getenv("LIVEKIT_API_SECRET", "").strip(),
            dry_run=raw_dry not in ("0", "false", "no"),
        )

    @property
    def is_configured(self) -> bool:
        return all(
            [
                self.twilio_account_sid,
                self.twilio_auth_token,
                self.twilio_from_number,
                self.livekit_url,
                self.livekit_api_key,
                self.livekit_api_secret,
            ]
        )


class TwilioLiveKitAdapter:
    """Thin safety-gated bridge between MCP tools and Twilio + LiveKit."""

    def __init__(
        self,
        config: TwilioLiveKitConfig | None = None,
        guard: PreDialGuard | None = None,
    ) -> None:
        self.config = config or TwilioLiveKitConfig.from_env()
        self.guard = guard or PreDialGuard()

    def preflight(self, to_number: str, *, dry_run: bool | None = None) -> SafetyCheckResult:
        """Validate a destination before creating any SIP leg or LiveKit room."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        return self.guard.check(to_number, dry_run=effective_dry_run, consume_quota=False)

    def place_call(
        self,
        to_number: str,
        *,
        room_name: str,
        dry_run: bool | None = None,
    ) -> dict[str, object]:
        """Place a SIP call via Twilio -> LiveKit (dry-run by default)."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        check = self.preflight(to_number, dry_run=effective_dry_run)
        if not check.allowed:
            return {
                "placed": False,
                "reason": check.reason,
                "rule_triggered": check.rule_triggered,
                "sip_diagnostic": check.diagnostic.model_dump() if check.diagnostic else None,
            }

        if effective_dry_run:
            return {
                "placed": False,
                "dry_run": True,
                "room_name": room_name,
                "to_number": check.normalized_number,
                "reason": "Dry-run enabled; no Twilio PSTN call placed.",
            }

        if not self.config.is_configured:
            raise RuntimeError(
                "Twilio/LiveKit credentials are missing. Set TWILIO_ACCOUNT_SID, "
                "TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER, LIVEKIT_URL, LIVEKIT_API_KEY, "
                "and LIVEKIT_API_SECRET in the environment."
            )

        raise NotImplementedError(
            "Live PSTN dialing requires installing the optional 'twilio-livekit' extra "
            "and wiring your LiveKit SIP trunk ID. Use the offline sandbox for local demos."
        )
