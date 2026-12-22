# Devpost Submission Draft — voice-inquiry-mcp

> Copy/paste each section below into Devpost. Replace `<JUDGE_TEST_NUMBER>` only in the private Devpost judging field (never commit a real phone number to the public repository).

---

## Project Title

**voice-inquiry-mcp**

## Tagline (≤ 60 chars)

Multilingual phone inquiry MCP with safety & etiquette gates

*(60 characters)*

## Inspiration

Most voice AI demos shine in quiet web browsers and collapse the second they dial a real store. Real-world phone calls hit nested "Press 1" ARS menus, long stretches of hold music, noisy handoffs to human clerks, and ambiguous replies like *"maybe next Tuesday, I'm not sure."* Worse, naive agents hang up abruptly before a farewell finishes playing—or hallucinate *"in stock!"* from a hedged answer.

We wanted an open-source phone inquiry tool focused on **big, practical work—not small talk**—that any MCP-compatible AI assistant can invoke safely across languages (`en-US`, `ko-KR`, `ja-JP`) without risking surprise phone bills, rude disconnects, or fabricated answers.

## What it does

**voice-inquiry-mcp** is a lightweight, MIT-licensed Model Context Protocol (MCP) server built for **Twilio Elastic SIP Trunking + LiveKit Cloud**. It pairs realtime voice calling with tested code checks:

- **2-Stage IVR / ARS DTMF Navigation (`IvrNavigator`)**: Handles `auto`, `guided`, and `preset` modes using RFC 4733 DTMF digits (`1 → 2`) with a full `ivr_path[]` audit log.
- **Hold-Music Detector & Auto-Resume (`HoldDetector`)**: Recognizes hold music and waiting prompts in English, Korean, and Japanese, suppresses agent inquiry speech while on hold, and resumes the moment a human associate picks up.
- **Live Whisper (`WhisperManager`)**: `whisper_to_call(call_id, instruction)` injects private mid-call operator instructions (`queued → injected → consumed`) without speaking the raw instruction verbatim to the callee.
- **Outbound realtime hangup**: The live outbound realtime session says the closing summary and goodbye, calls `finish_call` (refused until `summary_spoken` unless near the cap), and deletes the room in its cleanup path (`_delete_room`).
- **Realtime Stock Answer & Proof Receipt**: The realtime judge records the answer with one `record_stock_answer(stock, hold, evidence_quote, reason)` tool call, together with the clerk's words as evidence. Invalid tool calls, missing answers, errors, timeouts and stale transcripts resolve to `uncertain` with the clerk's quote.
- **Auto-Fallback Multi-Store Race (`check_inventory_fallback`)**: Calls candidate stores sequentially, skips automatically on `denied`, `SIP 480`, timeout, or no-answer, and stops only on verified confirmation.
- **Persona Profiles & Confidentiality Redaction**: Switch between `personal` and `business` personas (or custom local JSON files). The `business` persona enforces crisp tone and actively redacts blocked confidentiality phrases (e.g., `internal budget`, `client name`, `nda`) before outbound speech is sent or recorded.
- **Live Operator Console & A2P-Aware Web Receipt**: Zero-build stdlib HTTP dashboard (`127.0.0.1:8765`) for launching sandbox inquiries, monitoring live phase badges (`IVR`/`HOLD`/`HUMAN`/`FAREWELL`/`DONE`), sending manual DTMF/whispers, and opening the **Web / JSON Proof Receipt** (`/api/calls/{id}/receipt`). Because US A2P 10DLC carrier rules restrict outbound SMS for new numbers, the Web/JSON Proof Receipt is primary while Twilio SMS stays optional.
- **Pre-Dial Safety Guards (`PreDialGuard`)**: Hard-blocks emergency (`911`, `112`, `119`, `110`, `1339`, `999`, `000`), toll-free (`0120`), and premium (`060`, `1-900`) prefixes; enforces `dry_run=true` by default, explicit allowlist for live calls, 180 s hard duration cap, hourly rate limit (10 calls/hr), no auto-redial, and actionable `SIP 480` diagnostics.
- **Judge Phone Line (inbound phone-network calls live; outbound Twilio US calls blocked — `judge_line.py`, `judge_voice.py`, `judge_realtime.py`)**: LiveKit Cloud agents, routing, caps, and a realtime judge are deployed and verified over LiveKit Cloud WebRTC. The judge agent uses LiveKit Inference `openai/gpt-realtime-2.1` (voice `marin`, speed `1.08`, barge-in, `ServerVad` threshold `0.55`/prefix `260 ms`/silence `250 ms`) with `gpt-4o-mini-transcribe` and auto-detected caller language. The realtime model speaks with its own voice (AI-assistant disclosure and opening stock+hold question, follow-ups, localized hold question, closing summary, goodbye) and decides through one tool, `record_stock_answer(stock, hold, evidence_quote, reason)`, recording the answer together with the clerk's words as evidence; code keeps only thin structural checks (tool schema, a recorded clerk turn, stale transcript), fails closed to `uncertain` on no tool call, invalid arguments, a call before the clerk spoke, error, timeout or stale transcript, feeds the recorded result back for the closing summary, and enforces caps (300 s, 3 per caller, 40 global), ledger auth, `finish_call` summary gate and a 20-second silence goodbye. `LoopbackInquiryFlow`, `sandbox.py` and outbound `InquirySessionRuntime.finalize_result(_async)` use the same thin check. The line opens in English and follows the caller's language; there is no key menu. Inbound calls over the phone network work; outbound calls through Twilio to US numbers are still blocked by the account (Twilio error 32203).

## How we built it

- **Core MCP Server & Guards (Python 3.11+ / Pydantic)**: Zero external SDKs required to run the full offline simulator, HTTP/stdio MCP transports, Live Operator Console, and unit tests.
- **Twilio Elastic SIP + LiveKit Cloud Adapters**:
  - `voice_inquiry_mcp.adapters.livekit_agent` (`agent_name="voice-inquiry-mcp"`) wraps the deterministic runtime inside a LiveKit Cloud room bridge with RFC 4733 `publish_dtmf`, reliable data-channel events, defensive RPC/timestamp parsing, playback-completion gating, and a secret-free `check_live_readiness()` check.
  - `voice_inquiry_mcp.adapters.sandbox_ivr_agent` (`agent_name="voice-inquiry-sandbox-ivr"`) simulates a judge-facing 2-stage ARS store IVR -> hold music -> human pickup -> configurable `confirmed` / `denied` / `uncertain` outcome in `en-US`, `ko-KR`, and `ja-JP`.
  - Inbound Twilio SMS webhook scaffold (`POST /webhooks/twilio/sms`) fails closed without `twilio_auth_token`, validates HMAC-SHA1 `X-Twilio-Signature` against an explicit `webhook_public_url` (preventing spoofed `Host` header bypasses behind proxies/tunnels), and bounds the in-memory `inbound_sms_log` with `collections.deque`.
- **Optional Android Local-SIM Bridge Concept**: Documented in `docs/adapters/android.md` for markets where local mobile origination is preferred over international SIP trunks.

## Challenges we ran into

1. **Preventing "polite" agents from hanging up too early**: An LLM saying *"thank you"* mid-conversation isn't a farewell, and cutting audio as speech starts clips it. On the judge line and in the live outbound realtime session, the realtime model says its own closing summary and goodbye, then calls `finish_call`; the outbound session deletes the room in its cleanup path (`_delete_room`).
2. **Handling hedged stock answers**: Clerks often hedge (*"probably next week"*, *"I'm not sure"*, *"maybe in the afternoon"*). The realtime judge model carries the honesty rules in its instructions with EN/KO/JA examples and records the answer together with the clerk's words as evidence in one `record_stock_answer` tool call; code checks only the schema and that a clerk turn was recorded. Sources, instructions/meta talk, hedges, other stores, past/future, caveats, questions back and retractions are covered in the model's instructions.
3. **Keeping Korean `010` mobile vs. international `010` IDD safe**: Prefix-matching `010` naively blocks valid domestic calls or misses international toll-free paths. Country-aware normalization in `PreDialGuard` separates true IDD prefixes from domestic mobile numbers while keeping emergency and toll-free hard-blocks intact.
4. **Hardening webhook & RPC boundaries**: Real tunnels rewrite `Host` headers and live RPC streams can deliver malformed JSON or negative timestamps. Adding explicit `webhook_public_url` signature verification, a bounded `deque` SMS log, and defensive RPC/timestamp parsing kept the runtime resilient.

## Accomplishments that we're proud of

- **100% offline-testable out of the box** — judges can clone the MIT repo, run `pytest -v`, explore all 3 languages (`en-US`, `ko-KR`, `ja-JP`), and drive the Live Operator Console in under a minute with zero paid credentials.
- **Zero-collision multi-agent LiveKit architecture** — pinned `agent_name` values let the inquiry agent and mock store IVR share a single LiveKit project cleanly without interfering with unrelated trunks.
- **Confidentiality & safety baked into code, not just prompts** — persona redaction, whisper non-leak sanitization, `PreDialGuard`, and the outbound realtime `finish_call` / `_delete_room` hangup path execute in code.
- **A2P 10DLC-aware Proof Receipt design** — delivers instant verifiable Web/JSON receipts without getting stuck on carrier SMS registration bottlenecks.

## What's next

- Expand verified language packs beyond `en-US`, `ko-KR`, and `ja-JP` (starting with `es-ES`, `fr-FR`, and `de-DE`).
- Add optional persistent receipt storage (SQLite) alongside the in-memory bounded console registry.
- Complete optional local-SIM Android companion prototype for domestic-only store lines.
- Add real-time audio energy / music classification hooks alongside transcript-based hold detection.

## Built with

- `python`
- `twilio` (Elastic SIP Trunking, Programmable SMS / TwiML webhook)
- `livekit` (LiveKit Cloud Agents, WebRTC, RFC 4733 DTMF, Data Channels & RPC)
- `model-context-protocol` (MCP `stdio` & Streamable HTTP `/mcp`)
- `pydantic`
- `pytest`
- `html` / `css` / `javascript` (zero-build Live Operator Console)

## Try It / Judge Instructions

- **GitHub Repository (MIT):** `https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp`
- **Quick Offline Demo (zero API keys needed):**
  ```bash
  git clone https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp.git
  cd voice-inquiry-mcp
  python3 -m pip install -e ".[dev]"
  python3 -m pytest -v
  PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765
  ```
- **Judge Phone Line — inbound phone-network calls live; outbound Twilio US calls blocked:** `<JUDGE_TEST_NUMBER>`
  - **Status: inbound calls over the phone network work.** On 2026-12-22 two inbound calls reached the judge line and in both the clerk side was spoken by another AI assistant. The first (14:57 KST) was wrongly turned into uncertain by the old quote check, now fixed (the quote match is logged as `evidence_match` and does not decide the result). The second (20:36 KST, version `8ZZTrCHXMuz4`) ended correctly: stock confirmed, hold agreed, the result spoken, and the agent ended the call. The line opens in English and follows the caller's language; there is no key menu. Outbound calls through Twilio to US numbers, including the loopback test, remain blocked by Twilio error 32203 (US Business Profile required); do not claim outbound calls work.
  - **Use the full number only in Devpost's private judging field;** public repo and docs keep it masked.
  - **Steps (judge plays the store clerk):**
    1. Call `<JUDGE_TEST_NUMBER>`. The app gives its AI-assistant disclosure and asks whether `Trail Shoes` are in stock and can be held for two hours in the model's own voice.
    2. Answer as the clerk in English, Korean, or Japanese, for example "Yes, we have it in stock and ready for pickup today" or "Sorry, that item is sold out." Caller language is auto-detected; there is no key menu.
    3. If stock is confirmed, it asks whether it can hold one for two hours; answer "Yes", "Yes, we can hold one for two hours", or that it cannot.
    4. It says the closing summary that follows its recorded result, says goodbye, then hangs up. After 20 seconds of silence it also says a polite goodbye and hangs up.
  - **Caps (enforced in code):** max 5 minutes per call (measured from call start), 3 calls per caller per day, 40 calls per day globally, no outbound dialing from an inbound call, 20-second silence timeout. Ledger errors fail closed; a caller over the limit hears a short unavailable message and is disconnected.
  - **Honest result:** the realtime model records its outcome with `record_stock_answer(stock, hold, evidence_quote, reason)`, together with the clerk's words as evidence; code logs whether that quote matches a clerk turn as `evidence_match` and does not let it decide the result. The tool result is fed back with the closing summary so the model restates what it recorded; no tool call, invalid arguments, a call before the clerk spoke, an error, a timeout or a stale transcript all resolve to `uncertain`.
  - **PSTN loopback recording (blocked):** Twilio origination and loopback-only recording are configured; the AI inquiry agent calls the same judge number through the existing Twilio outbound trunk toward the mock store IVR, and recording is turned off before judging. Twilio error 32203 blocks the loopback until the US Business Profile requirement is met; no loopback recording exists yet.
- **Live Readiness Check (never prints secret values):**
  ```bash
  PYTHONPATH=src python3 -c 'import json; from voice_inquiry_mcp.adapters.livekit_agent import check_live_readiness; print(json.dumps(check_live_readiness(), indent=2))'
  ```
