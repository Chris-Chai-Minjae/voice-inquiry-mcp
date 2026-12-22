# voice-inquiry-mcp

**Calls the store for you and reports only what the clerk said.**

An open-source MCP server for phone inquiries. It presses through phone menus,
waits out hold music, takes private notes from you mid-call, says goodbye before
it hangs up, and returns confirmed, denied or uncertain with the clerk's exact
words. Built on Twilio Elastic SIP Trunking and LiveKit Cloud, in English,
Korean and Japanese. MIT license.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/assets/architecture-dark.png">
  <img alt="An MCP client calls voice-inquiry-mcp. The realtime model handles the conversation with record_stock_answer; tested checks include PreDialGuard, IvrNavigator, HoldDetector and WhisperManager. Transports: LiveKit Cloud rooms (verified), Twilio Elastic SIP (inbound judge line live; outbound US calls blocked by Twilio 32203) and an offline sandbox." src="site/assets/architecture-light.png">
</picture>

## Quick start, no keys needed

```bash
git clone https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp.git
cd voice-inquiry-mcp
python3 -m pip install -e ".[dev]"
python3 -m pytest -q                # offline, no credentials
PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765
```

Open `http://127.0.0.1:8765` and run a sandbox call. Nothing dials out.

## For judges

Twilio Voice AI Hackathon, Track 1. Dial `<JUDGE_TEST_NUMBER>` (listed in the
Devpost submission) and play the store clerk. The line opens in English and
follows the clerk's language; there is no key menu. The AI plays the customer and
reads its result back in one sentence. Inbound calls over the phone network
work: on 2026-12-22 two inbound calls reached the judge line, in both the clerk
side was spoken by another AI assistant, the first (14:57 KST) was wrongly
turned into uncertain by the old quote check (now fixed), and the second
(20:36 KST, version `8ZZTrCHXMuz4`) ended correctly with stock confirmed, hold
agreed, the result spoken and the agent ending the call. Outbound calls through
Twilio to US numbers are still blocked by the account (Twilio error 32203).
Guide: [Test it in 60 seconds](https://chris-chai-minjae.github.io/voice-inquiry-mcp/judge-guide.html)
([one-page PDF](submission/judge-guide.pdf)). Project page:
[chris-chai-minjae.github.io/voice-inquiry-mcp](https://chris-chai-minjae.github.io/voice-inquiry-mcp/).

## Architecture

```mermaid
flowchart TD
    Client["MCP Client (stdio / Streamable HTTP /mcp)"] --> Server["VoiceInquiryMcpServer"]
    Server --> Guard["PreDialGuard (Country Safety Packs)"]
    Guard --> IVR["IvrNavigator (auto / guided / preset)"]
    IVR --> Hold["HoldDetector (Hold Music & Auto-Resume)"]
    Hold --> Whisper["WhisperManager (Private Operator Injection)"]
    Whisper --> Judge["Realtime model (own voice, record_stock_answer)"]
    Judge --> Receipt["Thin checks + SMS Proof Receipt"]
    Server --> Fallback["check_inventory_fallback (Multi-Store Race)"]
    Server -. optional .-> Twilio["Twilio Elastic SIP + LiveKit Adapter"]
    Server -. offline demo .-> Sandbox["Sandbox Mock Store IVR Simulator"]
```

## 3 Killer Features

1. **Hold-Music Detector & Auto-Resume (`hold_detector.py`)**
   Detects hold music and repeated waiting prompts in `en-US`, `ko-KR`, and
   `ja-JP` (`"Please hold"`, `"잠시만 기다려"`, `"そのままお待ち"`), suppresses
   agent inquiry speech while waiting, and resumes immediately on human pickup.
2. **Live Whisper (`whisper.py`)**
   `whisper_to_call(call_id, instruction)` queues private operator instructions
   for the *next* agent turn (`queued` -> `injected` -> `consumed`) without
   speaking the raw instruction verbatim to the callee.
3. **Auto-Fallback Multi-Store Comparison (`fallback.py`)**
   `check_inventory_fallback(targets[], item, caller_lang, dry_run)` calls
   candidate stores sequentially, skips automatically on `denied`, `SIP 480`,
   timeout, or no-answer, never treats `uncertain` as `confirmed`, and returns
   structured comparison JSON plus a concise SMS Proof Receipt.

## Quickstart

Requires Python 3.11+ and `pydantic` (no Twilio/LiveKit keys needed for local
demos or tests).

```bash
python3 -m pip install -e ".[dev]"
pytest -v
```

### Run the 3-Second Offline Sandbox Demo

```bash
PYTHONPATH=src python3 -m voice_inquiry_mcp demo --lang en-US --outcome confirmed
PYTHONPATH=src python3 -m voice_inquiry_mcp demo --lang ko-KR --outcome uncertain
PYTHONPATH=src python3 -m voice_inquiry_mcp demo --lang ja-JP --outcome denied
```

### Start the MCP Server

```bash
# stdio transport
PYTHONPATH=src python3 -m voice_inquiry_mcp stdio

# Streamable HTTP transport (/mcp, optional Bearer auth)
VOICE_INQUIRY_BEARER_TOKEN=dev-token \
  PYTHONPATH=src python3 -m voice_inquiry_mcp http --host 127.0.0.1 --port 8080
```

### Launch the Live Operator Console

```bash
PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765
# Open http://127.0.0.1:8765/
```

The console binds to `127.0.0.1` by default (zero frontend build step, strict
XSS escaping, optional `--bearer-token` required for non-loopback hosts) and
lets you run sandbox inquiries (`confirmed` / `denied` / `uncertain` /
`sip_480`), choose a persona profile (`personal` / `business`), inspect the
`ivr_path[]` stepper and transcript, queue private live whispers, press manual
RFC 4733 DTMF digits, and open the **Web / JSON Proof Receipt** link.

### Persona Profiles & Proof Receipt Channels

- **Persona Packs** (`src/voice_inquiry_mcp/persona_packs/`): switch between
  `personal` (friendly personal errands/inventory/bookings), `business` (crisp
  vendor/office inquiries with strict disclosure/confidentiality guards), or a
  custom JSON file via `call_and_inquire(..., persona="business")` and the
  console dropdown.
- **Primary Receipt Channel — Web / JSON**: Because US A2P 10DLC carrier rules
  limit outbound SMS for new numbers, the **Web Proof Receipt / JSON endpoint**
  (`/api/calls/{id}/receipt`) is the primary receipt channel. Twilio outbound
  SMS stays optional (`dry_run=True` by default).
- **Inbound SMS Webhook Scaffold**: `POST /webhooks/twilio/sms` accepts Twilio
  form or JSON payloads with optional HMAC-SHA1 `X-Twilio-Signature` validation
  and returns escaped TwiML XML.

## Exposed MCP Tools

| Tool | Purpose |
| --- | --- |
| `call_and_inquire` | Run a safety-gated phone inquiry (sandbox dry-run by default) |
| `send_dtmf` | Send a manual DTMF digit and append to `ivr_path[]` |
| `whisper_to_call` | Queue a private operator instruction for the next turn |
| `check_inventory_fallback` | Sequentially compare multiple stores with auto-fallback |
| `get_call_result` | Return structured `CallResult` JSON |
| `get_transcript` | Return timestamped transcript turns |
| `list_policies` | List etiquette language packs and country safety packs |
| `cancel_call` | Request call cancellation |

## Safety & Etiquette Guarantees

| Guardrail | Behavior |
| --- | --- |
| Emergency numbers | Hard-blocked (`911`, `112`, `119`, `110`, `1339`, `999`, `000`) |
| Toll / premium / toll-free | Hard-blocked prefixes (`060`, `0120`, `1-900`, short codes) |
| Dry-run default | `dry_run=True` by default; real PSTN calls require `allowlist` |
| Hard duration & rate cap | `max_duration_sec=180`, `max_calls_per_hour=10`, no auto-redial |
| SIP diagnostics | `SIP 480` on `0120` from US origination yields actionable fallback hint |
| Outbound realtime hangup | The live outbound realtime session says the closing summary and goodbye, calls `finish_call` (refused until `summary_spoken` unless near the cap), and deletes the room in its cleanup path (`_delete_room`). |
| Language packs | Verified: `en-US`, `ko-KR`, `ja-JP`; others fall back to `default` (`experimental`) |
| Stock answer check | Realtime model records one `record_stock_answer` tool call with the clerk's words as evidence; code checks the tool schema and that a clerk turn was recorded, and logs whether the quote matches a clerk turn as `evidence_match`. Missing tool calls, invalid arguments, calls before the clerk spoke, errors, timeouts and stale transcripts resolve to `uncertain` |

## Twilio Elastic SIP + LiveKit Integration

Copy `.env.example` to `.env` and configure:

- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`
- `VOICE_INQUIRY_DRY_RUN=true` (leave `true` until allowlist is configured)

See `src/voice_inquiry_mcp/adapters/twilio_livekit.py` for the env-driven
adapter scaffold, [docs/adapters/android.md](docs/adapters/android.md) for
the optional local SIM bridge concept, and [docs/demo-script-3min.md](docs/demo-script-3min.md)
/ [docs/devpost-submission-draft.md](docs/devpost-submission-draft.md) for the
hackathon demo storyboard and submission draft.

Check live worker readiness without printing any secret values:

```bash
PYTHONPATH=src python3 -c 'import json; from voice_inquiry_mcp.adapters.livekit_agent import check_live_readiness; print(json.dumps(check_live_readiness(), indent=2))'
```

## Rebuild the Demo Video

The hackathon video is rebuilt from the recorded demo inputs, which stay outside
the repository in a local folder (the 3 LiveKit Cloud WAV files and
`livekit_call_log.json`; large media is never committed).

```bash
python3 scripts/build_demo_video.py
python3 scripts/build_demo_video.py --pstn-clip /path/to/pstn-loopback.wav
python3 scripts/build_demo_video.py --pstn-clip /path/to/pstn-loopback.mp4 --out /path/to/demo-v2.mp4
```

- Requires Pillow, `ffmpeg` / `ffprobe`, and macOS `say` for the narration.
- Without `--pstn-clip`, the PSTN slot stays a clearly marked placeholder.
- With `--pstn-clip <wav|mp4>`, that real recording replaces the PSTN
  placeholder slot and captions; MP4 clips with a video stream are letterboxed
  behind the caption safe zone. Clips are trimmed only if needed to stay under
  2:59.
- The outputs land next to `--out` (`voice-inquiry-mcp-demo-v2.mp4` by default):
  6 keyframes named `keyframe_v2_01_title.png`, `keyframe_v2_02_architecture.png`,
  `keyframe_v2_03_pstn.png`, `keyframe_v2_04_console_live_call.png`,
  `keyframe_v2_05_receipt_and_safety.png`, `keyframe_v2_06_judge_line.png`.
- Captions render in a reserved bottom safe zone below the footer and below the
  console Proof Receipt panel. The judge line stays masked as
  `<JUDGE_TEST_NUMBER>`.

## License

MIT License — Chris Chai (`alsddong@gmail.com`).
