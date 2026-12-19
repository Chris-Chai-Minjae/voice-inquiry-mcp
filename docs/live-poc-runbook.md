# Live PoC Runbook: Twilio Elastic SIP + LiveKit Cloud

This runbook connects **voice-inquiry-mcp** to an existing Twilio phone number and
Elastic SIP Trunk plus a LiveKit Cloud project — **without** touching any unrelated
existing SIP trunk or placing unapproved PSTN calls.

## Safety Baseline (Read First)

- Keep `VOICE_INQUIRY_DRY_RUN=true` until Steps 1–3 pass.
- Set a **$5 spend alert** in Twilio Billing (`Billing -> Usage Triggers -> Add`)
  before enabling any real PSTN call or SMS.
- Use a **separate** Elastic SIP Trunk / origination rule for `voice-inquiry-mcp`.
  Do **not** modify any existing production trunk.
- Pin explicit `agent_name` values so workers never collide on a shared LiveKit project:
  - Inquiry agent: `voice-inquiry-mcp`
  - Mock store IVR: `voice-inquiry-sandbox-ivr`
- Real PSTN calls remain gated by `PreDialGuard` (emergency numbers, short codes,
  premium/toll-free prefixes, allowlist, 180 s cap, hourly rate limit, no auto-redial).

---

## Step 1: Prepare Environment

1. Copy the template:
   ```bash
   cp deploy/env.live.example deploy/.env.live
   cp deploy/livekit.toml.example livekit.toml
   ```
2. Install optional runtime extras in a clean virtualenv:
   ```bash
   pip install -e '.[livekit,twilio-livekit,mcp]'
   ```
3. Fill in `deploy/.env.live` with your own credentials (never commit `.env.live`
   or `livekit.toml` if they contain secrets or real numbers).

## Step 2: Configure a Dedicated Twilio Elastic SIP Trunk

1. In Twilio Console, create a **new** Elastic SIP Trunk (e.g., `voice-inquiry-mcp-poc`).
2. Add a **Termination** SIP URI (e.g., `voice-inquiry-mcp-poc.pstn.twilio.com`) and
   attach credentials or IP allowlist.
3. Add an **Origination** rule pointing to your LiveKit Cloud SIP endpoint (keep this
   separate from any unrelated trunk origination rule).
4. Assign your test Twilio number **only** if it is not serving another live workflow.
5. Restrict **Voice Geographic Permissions** to the single country needed for your test.
6. Confirm the **$5 Usage Trigger** alert is active (Twilio Console -> Monitor -> Alerts /
   Billing -> Usage Triggers, Trigger Type = `totalprice`, Trigger Value = `5.00`).

## Step 3: Verify Offline Sandbox & LiveKit Workers (Zero Spend)

1. Run the offline test suite and CLI demos first:
   ```bash
   python3 -m pytest -v
   voice-inquiry-mcp demo --lang en-US
   voice-inquiry-mcp demo --lang ko-KR
   voice-inquiry-mcp demo --lang ja-JP
   ```
2. Start the judge-facing mock IVR worker (`agent_name="voice-inquiry-sandbox-ivr"`):
   ```bash
   set -a && source deploy/.env.live && set +a
   python3 -m voice_inquiry_mcp.adapters.sandbox_ivr_agent dev
   ```
3. Start the inquiry worker (`agent_name="voice-inquiry-mcp"`):
   ```bash
   set -a && source deploy/.env.live && set +a
   python3 -m voice_inquiry_mcp.adapters.livekit_agent dev
   ```
4. Dispatch a dry-run job into room `inquiry-session-poc-001` and verify:
   - `PreDialGuard` allows the allowlisted test number and blocks emergency/toll-free numbers.
   - `IvrNavigator` logs DTMF steps (`1 -> 2`).
   - `HoldDetector` suppresses inquiry speech during `[hold music]` and resumes on human greeting.
   - `EtiquetteGate` blocks hangup until the farewell completes playback.

## Step 4: Verify 1 Live Sandbox Call + 1 SMS Proof Receipt

1. Put **only** your own controlled test number in `VOICE_INQUIRY_ALLOWLIST`.
2. Preview the SMS Proof Receipt in dry-run mode (zero Twilio SMS spend):
   ```bash
   python3 -c '
   from voice_inquiry_mcp.adapters.sms_receipt import SmsReceiptSender
   sender = SmsReceiptSender()
   print(sender.send("Receipt: Demo Store | CONFIRMED (90%) | Etiquette: VERIFIED", to_number="+15550102"))
   '
   ```
3. Only after explicit approval:
   - Set `VOICE_INQUIRY_DRY_RUN=false` in your local shell (do not commit).
   - Place **one** allowlisted test call to the sandbox IVR / controlled test line.
   - Send **one** SMS Proof Receipt to `TWILIO_SMS_TO_NUMBER`.
   - Immediately reset `VOICE_INQUIRY_DRY_RUN=true`.

## Step 5: Capture the 3-Minute Demo Video

Recommended timeline (~180 seconds):

1. **0:00–0:25** — Problem & architecture: Twilio Elastic SIP + LiveKit Cloud + MCP (`dry_run` safety gates).
2. **0:25–1:05** — `en-US` sandbox demo: 2-stage ARS (`1 -> 2`), hold music suppression, pickup greeting, Whisper injection (not leaked verbatim), etiquette-verified farewell.
3. **1:05–1:50** — `ko-KR` / `ja-JP` multilingual check: evidence quote preservation, conservative `uncertain` on hedged replies, P2 `010` domestic mobile vs IDD safety guard.
4. **1:50–2:30** — Safety diagnostics: SIP 480 on `0120`, emergency & toll-free hard-block, 180 s cap, hourly rate limit.
5. **2:30–3:00** — SMS Proof Receipt output + LiveKit room (`inquiry-session-{id}`) and separate `agent_name` wiring overview.
