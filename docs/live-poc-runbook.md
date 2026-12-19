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

Recommended timeline (target **~2:45**, leaving a 15 s buffer under the 3:00 cap):

1. **0:00–0:20** — Hook & title card: common voice-AI failures vs `voice-inquiry-mcp`.
2. **0:20–0:45** — Architecture: deterministic guards (`PreDialGuard` → `IvrNavigator` → `HoldDetector` → `WhisperManager` → `EtiquetteGate` → `Extractor`), LiveKit Cloud pinned `agent_name` workers, optional Android local-SIM bridge.
3. **0:45–0:57** — **PSTN Dial-In Segment (placeholder until Twilio access is attached)**: replace this slot with a live PSTN recording to `<JUDGE_TEST_NUMBER>` once the dedicated Elastic SIP Trunk origination rule is active.
4. **0:57–1:48** — Live Operator Console + **real LiveKit Cloud WebRTC call audio** (`en-US` confirmed): 2-stage ARS (`1 -> 2` RFC 4733 DTMF), hold music suppression + auto-resume, private Live Whisper (`queued -> injected -> consumed`, zero verbatim leak), 3-state `EtiquetteGate` farewell verification.
5. **1:48–2:15** — Anti-hallucination receipt & A2P 10DLC design: `ko-KR` `uncertain` Web/JSON Proof Receipt (`/api/calls/{id}/receipt`), `personal` vs `business` confidentiality redaction, optional SMS note.
6. **2:15–2:45** — Safety guards (`911`/`0120`/`060` hard-block, `180s` cap, `10 calls/hr`, `dry_run=True` default), `pytest -v` green output, MIT end card & `<JUDGE_TEST_NUMBER>`.

## LiveKit Cloud Room-to-Room Verification (Pre-PSTN Baseline)

Before attaching Twilio credentials, verify `voice-inquiry-mcp` and
`voice-inquiry-sandbox-ivr` end to end over real **LiveKit Cloud WebRTC rooms**
(`$0.00` Twilio spend, zero changes to existing outbound SIP trunks):

1. Load `LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET` from your
   local env file (never print or commit values).
2. Confirm existing trunks/rules remain untouched (read-only check):
   - Outbound SIP trunks, inbound SIP trunks, and dispatch rules must be listed
     before and after; do **not** modify any unrelated trunk (e.g., an existing
     international outbound trunk).
3. Join a room named `inquiry-session-<id>` with:
   - `LiveKitMediaBridge` (`agent_name="voice-inquiry-mcp"`) publishing audio +
     RFC 4733 DTMF tones;
   - `SandboxIvrLiveKitBridge` (`agent_name="voice-inquiry-sandbox-ivr"`)
     publishing 2-stage ARS prompts, hold music, human pickup greeting, and
     configured outcome (`confirmed` / `denied` / `uncertain`);
   - an optional recorder participant subscribing to both remote audio tracks.
4. Delete the temporary room after each run so no idle rooms remain.

> **Ready-to-run PSTN handoff (when Twilio access is attached):**
> 1. Read and record Twilio account balance **before** testing (via Twilio Console or the Twilio Balance API).
> 2. Back up the current Twilio phone number Voice URL / SIP Trunk configuration before changing anything.
> 3. Create a **separate** Elastic SIP Trunk (or inbound origination rule) pointing to your LiveKit Cloud SIP endpoint and a **separate** LiveKit inbound trunk / dispatch rule for `voice-inquiry-sandbox-ivr`. Do **not** alter any unrelated outbound trunk.
> 4. Keep `VOICE_INQUIRY_DRY_RUN=true` as the default; opt into live mode only for one allowlisted call to `<JUDGE_TEST_NUMBER>` (max 180 s), verify DTMF, hold music, etiquette gate, and receipt, then restore `VOICE_INQUIRY_DRY_RUN=true` and any modified number/trunk settings.
> 5. Read and record Twilio account balance **after** testing.
> 6. Never print, log, or commit real phone numbers, API keys, or Account SIDs.

### Live Verification Note (`IvrNavigator`)

During live LiveKit Cloud room testing with the English Stage 2 prompt
(`"Press 2 to speak with product staff, or 0 for operator."`), `IvrNavigator`
previously only matched `press <d> for <label>` and fell back to digit `0`.
`_DIGIT_OPTION_RE` in `src/voice_inquiry_mcp/ivr.py` now matches both
`press <d> for <label>` and `press <d> to <label>`, selecting digit `2`
(`speak with product staff`) reliably.
