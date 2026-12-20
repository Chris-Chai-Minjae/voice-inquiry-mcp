"""Create the LiveKit inbound trunk and dispatch rule for the judge line.

Requires LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET in the environment.
The judge phone number is passed as --number and is never committed to the repo.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from datetime import timedelta
from typing import Any

from livekit import api

INBOUND_TRUNK_NAME = "voice-inquiry-judge-inbound"
DISPATCH_RULE_NAME = "voice-inquiry-judge-dispatch"
JUDGE_AGENT_NAME = "voice-inquiry-mcp"
SANDBOX_AGENT_NAME = "voice-inquiry-sandbox-ivr"
REQUIRED_ENV = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")


def validate_number(number: str) -> str:
    clean = (number or "").strip()
    if not _E164_RE.fullmatch(clean):
        raise ValueError("--number must be a valid E.164 number such as +14155550100.")
    return clean


def require_env(env: dict[str, str] | None = None) -> None:
    source = os.environ if env is None else env
    missing = [name for name in REQUIRED_ENV if not str(source.get(name, "")).strip()]
    if missing:
        raise RuntimeError(
            "Missing required environment variables: " + ", ".join(missing)
        )


def mask_number(number: str) -> str:
    digits = "".join(ch for ch in number if ch.isdigit())
    if len(digits) <= 4:
        return "****"
    return "*" * (len(digits) - 4) + digits[-4:]


def inbound_trunk_drift(trunk: Any, number: str) -> list[str]:
    drift: list[str] = []
    if trunk.name != INBOUND_TRUNK_NAME:
        drift.append(f"inbound trunk name is {trunk.name!r}")
    if list(trunk.numbers) != [number]:
        drift.append("inbound trunk numbers do not match the judge number")
    if not trunk.HasField("max_call_duration") or trunk.max_call_duration.ToSeconds() != 300:
        drift.append("inbound trunk max_call_duration is not 300s")
    if not trunk.HasField("ringing_timeout") or trunk.ringing_timeout.ToSeconds() != 30:
        drift.append("inbound trunk ringing_timeout is not 30s")
    if trunk.media_encryption != api.SIPMediaEncryption.SIP_MEDIA_ENCRYPT_ALLOW:
        drift.append("inbound trunk media_encryption is not ALLOW")
    return drift


def dispatch_rule_drift(rule: Any, trunk_id: str) -> list[str]:
    drift: list[str] = []
    if rule.name != DISPATCH_RULE_NAME:
        drift.append(f"dispatch rule name is {rule.name!r}")
    if list(rule.trunk_ids) != [trunk_id]:
        drift.append("dispatch rule is not bound only to the judge inbound trunk")
    if rule.hide_phone_number:
        drift.append("dispatch rule hides the phone number")
    inner = rule.rule
    if inner.WhichOneof("rule") != "dispatch_rule_individual":
        drift.append("dispatch rule is not an individual caller rule")
    else:
        if inner.dispatch_rule_individual.room_prefix != "judge-":
            drift.append("dispatch rule room_prefix is not judge-")
    agents = {agent.agent_name: agent for agent in rule.room_config.agents}
    if set(agents) != {JUDGE_AGENT_NAME, SANDBOX_AGENT_NAME}:
        drift.append("dispatch rule agents do not match the two deployed agents")
    else:
        try:
            inquiry_meta = json.loads(agents[JUDGE_AGENT_NAME].metadata or "{}")
            sandbox_meta = json.loads(agents[SANDBOX_AGENT_NAME].metadata or "{}")
        except json.JSONDecodeError:
            drift.append("dispatch rule agent metadata is not valid JSON")
        else:
            if inquiry_meta.get("role") != "inquiry":
                drift.append("inquiry agent metadata role is not inquiry")
            if sandbox_meta.get("role") != "sandbox":
                drift.append("sandbox agent metadata role is not sandbox")
    return drift


async def ensure_inbound_trunk(lk: api.LiveKitAPI, number: str) -> Any:
    existing = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())
    for trunk in existing.items:
        if trunk.name == INBOUND_TRUNK_NAME or number in list(trunk.numbers):
            return trunk
    request = api.CreateSIPInboundTrunkRequest(
        trunk=api.SIPInboundTrunkInfo(
            name=INBOUND_TRUNK_NAME,
            numbers=[number],
            max_call_duration=timedelta(seconds=300),
            ringing_timeout=timedelta(seconds=30),
            media_encryption=api.SIPMediaEncryption.SIP_MEDIA_ENCRYPT_ALLOW,
        )
    )
    return await lk.sip.create_inbound_trunk(request)


async def ensure_dispatch_rule(lk: api.LiveKitAPI, trunk_id: str) -> Any:
    existing = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())
    for rule in existing.items:
        if rule.name == DISPATCH_RULE_NAME:
            return rule
    rule = api.SIPDispatchRule(
        dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix="judge-")
    )
    room_config = api.RoomConfiguration(
        agents=[
            api.RoomAgentDispatch(
                agent_name=JUDGE_AGENT_NAME,
                metadata=json.dumps({"role": "inquiry"}),
            ),
            api.RoomAgentDispatch(
                agent_name=SANDBOX_AGENT_NAME,
                metadata=json.dumps(
                    {
                        "role": "sandbox",
                        "lang": "en-US",
                        "outcome": "confirmed",
                        "mock_reply": (
                            "Yes, we have it in stock and we can hold one for two hours."
                        ),
                    }
                ),
            ),
        ]
    )
    request = api.CreateSIPDispatchRuleRequest(
        dispatch_rule=api.SIPDispatchRuleInfo(
            rule=rule,
            name=DISPATCH_RULE_NAME,
            trunk_ids=[trunk_id],
            hide_phone_number=False,
            room_config=room_config,
        )
    )
    return await lk.sip.create_dispatch_rule(request)


async def run(number: str) -> dict[str, Any]:
    clean = validate_number(number)
    require_env()
    lk = api.LiveKitAPI()
    try:
        trunk = await ensure_inbound_trunk(lk, clean)
        dispatch = await ensure_dispatch_rule(lk, trunk.sip_trunk_id)
        drift = inbound_trunk_drift(trunk, clean) + dispatch_rule_drift(
            dispatch, trunk.sip_trunk_id
        )
        result = {
            "status": "drift" if drift else "ok",
            "number": mask_number(clean),
            "inbound_trunk_id": trunk.sip_trunk_id,
            "inbound_trunk_name": trunk.name,
            "dispatch_rule_id": dispatch.sip_dispatch_rule_id,
            "dispatch_rule_name": dispatch.name,
            "agents": [JUDGE_AGENT_NAME, SANDBOX_AGENT_NAME],
            "drift": drift,
        }
        return result
    finally:
        await lk.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--number", required=True, help="Judge phone number in E.164 format.")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args.number))
    except (ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result["drift"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
