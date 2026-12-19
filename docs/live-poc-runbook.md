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
3. **0:45–0:57** — **PSTN Dial-In Segment**: real PSTN loopback recording to `<JUDGE_TEST_NUMBER>` (see **Live Judge Phone Line** below; the clip stays outside the repo and uses the masked number).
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


## Judge Phone Line (Ready to Activate — PSTN Unverified)

> **Status: READY TO ACTIVATE, PSTN UNVERIFIED.** The LiveKit Cloud agents, inbound trunk, and dispatch rule are created, and judge mode, mock store, routing, and caps pass over LiveKit Cloud WebRTC. The Twilio origination URI is **not yet set**, and PSTN loopback test calls currently end with **SIP 403**. The judge number is **not yet live for PSTN dial-in**. Do not describe the phone line as working over PSTN until the loopback and judge-mode PSTN tests pass.

Real phone numbers, trunk/dispatch/agent IDs, and the project SIP URI are kept out of this public repo. Use the placeholders below, and print the real identifiers only to the local terminal with `scripts/setup_judge_line.py`.

### Deployed LiveKit Cloud agents (LiveKit side)

| Dispatch name | Agent ID | Region | Role |
| --- | --- | --- | --- |
| `voice-inquiry-mcp` | `<LIVEKIT_INQUIRY_AGENT_ID>` | `us-east` | Judge mode on inbound calls; loopback inquiry initiator when dispatched with `mode=loopback`; branches on the SIP caller attribute |
| `voice-inquiry-sandbox-ivr` | `<LIVEKIT_SANDBOX_AGENT_ID>` | `us-east` | Mock store IVR when the SIP caller is `<OUTBOUND_CALLER_NUMBER>`; otherwise inactive |

Both agents run the voice pipeline from `src/voice_inquiry_mcp/judge_voice.py`: ElevenLabs Scribe STT + ElevenLabs TTS, Silero VAD, the deterministic `JudgeLineFlow` / `LoopbackInquiryFlow` / `SandboxIvrStateMachine`, and the existing `EtiquetteGate`, `HoldDetector`, `IvrNavigator`, and `extract_evidence`.

Live mode is opt-in. The code default remains `dry_run=True` (`JUDGE_LINE_LIVE_MODE` unset); deployment uses `JUDGE_LINE_LIVE_MODE=true` as a LiveKit Cloud agent secret.

### Agent secret names (values never committed)

- `JUDGE_LINE_LIVE_MODE=true`
- `JUDGE_LINE_AGENT_ROLE=inquiry` or `sandbox`
- `JUDGE_LINE_OUTBOUND_NUMBER=<OUTBOUND_CALLER_NUMBER>`
- `JUDGE_LINE_NUMBER=<JUDGE_TEST_NUMBER>`
- `JUDGE_LINE_LEDGER_SALT=<LEDGER_SALT>` (salted hashes only in the ledger)
- `JUDGE_LINE_ITEM=Trail Shoes`, `JUDGE_LINE_STORE_NAME=Demo Store`, `JUDGE_LINE_HOLD_HOURS=2`
- `JUDGE_LINE_PER_CALLER_DAILY_LIMIT=3`, `JUDGE_LINE_GLOBAL_DAILY_LIMIT=40`
- `JUDGE_LINE_SILENCE_TIMEOUT_SEC=20` (polite goodbye before the 5-minute cap)
- `ELEVENLABS_API_KEY=<secret>`
- `LIVEKIT_SIP_OUTBOUND_TRUNK_ID=<LIVEKIT_OUTBOUND_TRUNK_ID>` (the existing `japan-store-caller` outbound trunk; read-only use for loopback dialing)

`LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET` are injected by LiveKit Cloud and are not stored as agent secrets.

### Twilio Elastic SIP Trunking side (owner-approved, via muse)

| Item | Value / status |
| --- | --- |
| Judge number | `<JUDGE_TEST_NUMBER>` (US local; monthly cost $1.15; private report has the full number) |
| Trunk | `voice-inquiry-hackathon` (SID `<TWILIO_TRUNK_SID>`) |
| Termination URI | `voice-inquiry-hackathon.pstn.twilio.com` (TLS/SRTP secure trunking, credential list) |
| Origination URI | **Not set yet.** Target: `sip:<LIVEKIT_SIP_URI>;transport=tls` (priority 1, weight 1, enabled; TLS because secure trunking rejects plaintext; default TLS port 5061) |
| Call Recording | **Not enabled yet.** Planned: `Record from ringing` (single channel) only for the loopback capture, then disabled again before judging so judge calls are not recorded |
| Existing outbound number/trunk | `<OUTBOUND_CALLER_NUMBER>` / `japan-store-caller` (`<LIVEKIT_OUTBOUND_TRUNK_ID>`) left unchanged |

Steps on the Twilio side, in order:

1. Add the origination URI `sip:<LIVEKIT_SIP_URI>;transport=tls` to `voice-inquiry-hackathon` (priority 1, weight 1, enabled). Do not change `japan-store-caller` or `<OUTBOUND_CALLER_NUMBER>`.
2. Enable `Record from ringing` (single channel) on `voice-inquiry-hackathon` only for the loopback capture.
3. Run the loopback test and download the Twilio recording; then turn Call Recording off before judging.
4. Diagnose the current loopback `SIP 403`: inspect Twilio Call Logs/Debugger for the outbound call from `<OUTBOUND_CALLER_NUMBER>` to `<JUDGE_TEST_NUMBER>`. Likely causes are the account's Voice Geographic Permissions not including the destination country (`+1`) or a same-account Twilio-number call restriction. Enable only what is needed for this demo, within the call budget, then retry.

### LiveKit Cloud SIP side (created, ready)

| Item | Value |
| --- | --- |
| Inbound trunk | `voice-inquiry-judge-inbound` (`<LIVEKIT_INBOUND_TRUNK_ID>`) |
| Number | `<JUDGE_TEST_NUMBER>` |
| Max call duration | `300 s` (hard 5-minute cap at the trunk) |
| Media encryption | `ALLOW` (accepts Twilio TLS/SRTP) |
| Dispatch rule | `voice-inquiry-judge-dispatch` (`<LIVEKIT_DISPATCH_RULE_ID>`) |
| Dispatch type | Individual caller room, prefix `judge-`, phone number visible |
| Dispatched agents | `voice-inquiry-mcp` + `voice-inquiry-sandbox-ivr` (both receive role metadata) |

Create or verify both objects and check for drift with one command:

```bash
LIVEKIT_URL=... LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=... \
  python3 scripts/setup_judge_line.py --number "$JUDGE_TEST_NUMBER"
```

The script validates the E.164 number, checks the required LiveKit environment variables, reuses the named inbound trunk and dispatch rule if they already exist, and reports `status: drift` plus a `drift` list if the existing objects differ from the expected configuration. It prints the real identifiers only to the local terminal and never writes them to a file.

### Routing

Dispatch rules cannot filter on caller ID, so both deployed agents receive the inbound call and branch on the SIP participant attribute `sip.phoneNumber`:

1. `<OUTBOUND_CALLER_NUMBER>` (our own outbound trunk caller ID) → `voice-inquiry-sandbox-ivr` runs the mock store IVR. `voice-inquiry-mcp` exits its inbound job without starting a session, so a loopback call reaches the mock store over the real phone network.
2. Any other caller (a judge's phone) → `voice-inquiry-mcp` runs judge mode. `voice-inquiry-sandbox-ivr` exits its inbound job.
3. Only `judge_voice.py`'s explicit API-dispatched `mode=loopback` job creates a SIP participant, and it first passes `PreDialGuard` with an allowlist containing only `<JUDGE_TEST_NUMBER>`. An inbound call never triggers outbound dialing, and `JudgeLineGuardDecision.outbound_allowed` is always `False`.

### Judge mode (`voice-inquiry-mcp`)

Once PSTN activation is verified, the judge flow is:

1. The agent checks caps/auth before starting STT/TTS. On a blocked call it uses a TTS-only path for the short unavailable message.
2. It introduces itself as an AI assistant and plays the short DTMF menu: `1` English (default and on timeout), `2` Korean, `3` Japanese.
3. It asks its normal inquiry: "Do you have Trail Shoes in stock?" If the clerk confirms, it asks: "Could you hold one for me for two hours?"
4. It applies the honest extractor result: clear confirmation → `confirmed`, clear refusal → `denied`, hedged or unclear reply → `uncertain` with the verbatim `evidence_quote` preserved.
5. It reads one one-sentence summary of the result back, then a localized farewell. `EtiquetteGate` blocks hangup until farewell playback completes plus `1.0 s`; only then does it delete the room (SIP BYE).
6. Hold prompts/music suppress agent speech; the agent resumes the pending question when a human greeting is detected. After 20 seconds of silence it says a polite localized goodbye before any hard cap.

Enforced in code:

| Cap | Implementation |
| --- | --- |
| Max 5 minutes per call | `JudgeLineConfig.max_call_seconds` clamped to `<= 300`; inbound trunk `max_call_duration=300 s`; judge/loopback loops stop at the deadline; SIP participant request carries the same `max_call_duration` |
| Silence timeout | `JUDGE_LINE_SILENCE_TIMEOUT_SEC` default 20 s (clamped 5–120 s) with a polite localized farewell before hangup |
| Per-caller daily limit | `JudgeLineGuard` default `3` calls per normalized caller number per UTC day (`JUDGE_LINE_PER_CALLER_DAILY_LIMIT`); 10-digit US keys normalize to E.164 |
| Global daily cap | `JudgeLineGuard` default `40` calls per UTC day (`JUDGE_LINE_GLOBAL_DAILY_LIMIT`) |
| Cross-job persistence | Guard counts live in a lock-protected JSON ledger (`JUDGE_LINE_GUARD_LEDGER`, default `/tmp/voice-inquiry-judge-guard.json`) keyed by salted SHA-256 caller hashes (`JUDGE_LINE_LEDGER_SALT`), shared by separate job processes on the live agent instance; the day rolls at UTC midnight |
| Fail closed | Any ledger read, parse, or write error (missing, corrupt, unwritable) logs and denies the call with `ledger_error`; queries return zero remaining |
| No inbound-triggered outbound | Judge mode and mock store have no dialing code; only an API-dispatched loopback job calls `create_sip_participant` after `PreDialGuard`; guard decisions report `outbound_allowed=False` |
| Sandbox IVR rate cap | `voice-inquiry-sandbox-ivr` also passes `JudgeLineGuard` (`JUDGE_LINE_SANDBOX_GUARD_LEDGER`, default `/tmp/voice-inquiry-sandbox-guard.json`) before starting STT/TTS, in case the caller ID is spoofed to `<OUTBOUND_CALLER_NUMBER>` |

A caller over a cap hears a short blocked message ("Sorry, the judge line is unavailable right now. Thank you for calling. Goodbye.") and is disconnected. With one live replica, the file ledger gives process-wide caps across jobs; if the deployment autoscales to more than one instance, a cross-instance store is the remaining hardening item (the cap check itself is shared across job processes on each instance).

### PSTN loopback test (planned, not yet verified)

1. Once Twilio origination and temporary recording are applied, create a test room and dispatch `voice-inquiry-mcp` with metadata `{"mode":"loopback","target_number":"<JUDGE_TEST_NUMBER>"}`. This is an API-triggered dispatch, not an inbound call.
2. The inquiry agent first passes `PreDialGuard` with allowlist `<JUDGE_TEST_NUMBER>` only, then creates a SIP participant through the existing `japan-store-caller` outbound trunk (`<LIVEKIT_OUTBOUND_TRUNK_ID>`) into `<JUDGE_TEST_NUMBER>`, with `max_call_duration=300 s` and `ringing_timeout=30 s`.
3. Twilio should carry the call over PSTN to the same number, then over the TLS origination URI into LiveKit. Because the caller ID is `<OUTBOUND_CALLER_NUMBER>`, routing sends the inbound side to `voice-inquiry-sandbox-ivr` (mock store), while the test room keeps the inquiry agent on the outbound leg.
4. Over the real phone audio: the mock store plays its 2-stage ARS; the inquiry agent hears the prompts, sends RFC 4733 DTMF `1` then `2`, suppresses speech during hold music, waits for the human greeting, asks its combined stock + hold question, hears the mock store's `confirmed` answer, reads the one-sentence summary, and says goodbye. Both sides satisfy `EtiquetteGate` before hangup.
5. Turn Call Recording off after the capture; the demo clip uses the masked number only.

Current blocker: the last loopback attempt disconnected while `sip.callStatus=dialing` and the agent log showed `sip_status: 403`; Twilio origination is still empty and the 403 diagnosis is pending. No PSTN recording exists yet.

### Verification record

| Check | Result |
| --- | --- |
| `python3 -m pytest -q` | 158 passed |
| Judge mode E2E over LiveKit Cloud WebRTC (English, `1`) | Agent spoke menu, question, hold question, one-sentence confirmed summary, farewell; transcript verified |
| Judge mode E2E over LiveKit Cloud WebRTC (Korean, `2`) | Korean menu, Korean question/hold/summary/farewell; transcript verified |
| Mock store agent E2E over WebRTC | ARS `1 → 2`, hold prompt, human greeting, confirmed answer, farewell; transcript verified |
| Per-caller daily cap E2E (same caller, 4 calls) | Calls 1–3 spoke the language menu; call 4 spoke the blocked message and disconnected |
| PSTN loopback + recording | **Not verified yet** — Twilio origination unset; loopback attempts returned SIP 403; no recording exists |
| Real judge-mode PSTN calls | **Not run yet** — waiting for PSTN activation |
