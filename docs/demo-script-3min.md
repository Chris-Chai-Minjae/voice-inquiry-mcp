# voice-inquiry-mcp — 2m 45s Demo Script & Storyboard

**Target audience:** Twilio Voice AI Hackathon — Track 1 Judges  
**Total runtime:** **2:45** (leaves 15 s buffer under the 3:00 cap)  
**Audio style:** Crisp English voiceover (~140 wpm), no background music competing with dialogue  
**Safety note:** Run everything in offline sandbox mode (`dry_run=true`) or against `<JUDGE_TEST_NUMBER>`. Never commit or show real personal phone numbers or API secrets on screen.

---

## Pre-Recording Checklist

- [ ] Browser tab 1 open to `http://127.0.0.1:8765/` (Live Operator Console)
- [ ] Terminal window ready with `PYTHONPATH=src python3 -m voice_inquiry_mcp demo --lang ko-KR --outcome uncertain`
- [ ] Terminal window font >= 18 pt, clean dark theme, no personal env vars visible
- [ ] `README.md` Mermaid architecture diagram ready in Tab 2
- [ ] Confirm screen capture hides notifications, browser bookmarks, and `.env` files

---

## Shot-by-Shot Storyboard (2:45)

### Segment 1 — 0:00–0:20 | Hook: Why Phone AI Fails in the Real World

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 0:00–0:08 | Fast 4-panel montage of common voice-AI failures (frozen on ARS menu, talking over hold music, cutting off mid-goodbye, falsely reporting "In stock") | **"Demo voice AI talks. Real phone AI breaks."** |
| 0:08–0:20 | Cut to `voice-inquiry-mcp` title card + MIT badge + tagline | **voice-inquiry-mcp — Twilio Elastic SIP + LiveKit + MCP** |

**Voiceover (~45 words):**
> "Most voice AI demos fail the moment they dial a real store. They get stuck on press-one menus, talk straight over hold music, hang up without saying goodbye, and worst of all, turn 'maybe next week' into 'in stock.' We built **voice-inquiry-mcp** to fix all four."

---

### Segment 2 — 0:20–0:55 | Architecture + "Big Work, Not Small Talk"

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 0:20–0:38 | Show the `README.md` Mermaid architecture diagram, highlighting the deterministic pipeline: `PreDialGuard` -> `IvrNavigator` -> `HoldDetector` -> `WhisperManager` -> `EtiquetteGate` -> `Extractor` | **"Deterministic code guards around realtime AI."** |
| 0:38–0:55 | Pan down to the optional adapter layer (`Twilio Elastic SIP + LiveKit Cloud` with pinned `agent_name`, plus a quick callout to `docs/adapters/android.md` for local SIM bridging) | **MCP (`stdio` / `/mcp`) + Twilio Elastic SIP + LiveKit · Optional Android local-SIM bridge** |

**Voiceover (~80 words):**
> "Instead of chasing small talk, voice-inquiry-mcp handles the hard work of real phone calls behind a standard MCP server. Every call flows through Twilio Elastic SIP and LiveKit Cloud—with pinned agent names so workers never collide—and an optional Android local-SIM bridge concept for regions where domestic mobile lines matter. What makes it reliable isn't just a better prompt: every risky decision is wrapped in deterministic code guards for DTMF, hold music, operator whispers, farewell etiquette, and evidence extraction."

---

### Segment 3 — 0:55–1:45 | Live Console Demo (ARS -> Hold -> Whisper -> Etiquette)

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 0:55–1:10 | In Live Operator Console (`127.0.0.1:8765`), enter `Trail Running Shoes (Size 10)`, leave Persona on `personal`, Scenario `confirmed`, click **Start Inquiry** | **2-Stage ARS: DTMF `1 → 2` (RFC 4733)** |
| 1:10–1:24 | Zoom into the `ivr_path[]` stepper (`1 → 2`) and transcript showing `[HOLD] agent speech suppressed while waiting` followed by human pickup greeting resume | **Hold-Music Detector → Auto-Resume on Human Pickup** |
| 1:24–1:34 | Queue a live whisper: *"Ask if they can hold one for 2 hours."* Show `queued → injected → consumed` status badge while verifying the raw whisper text is **not** read verbatim to the callee | **Live Whisper: Private Injection (Zero Leak)** |
| 1:34–1:45 | Highlight the `EtiquetteGate` badge (`READY_TO_HANGUP`, `verified=true`). Briefly show side-by-side farewell lines for `en-US`, `ko-KR`, and `ja-JP` | **Code-Level Etiquette Gate: `en-US` / `ko-KR` / `ja-JP`** |

**Voiceover (~115 words):**
> "Let's watch it run in the Live Operator Console. We start a simulated flagship store call. First, the IVR navigator clears a two-stage ARS menu using RFC 4733 DTMF digits: one, then two. When hold music starts, the Hold Detector suppresses agent speech so it doesn't babble to a recording—then resumes immediately when a human picks up. Mid-call, an operator queues a private Live Whisper: 'ask if they can hold one for two hours.' It's injected privately and sanitized so the raw instruction never leaks verbatim. Finally, the Etiquette Gate locks hangup until the farewell in English, Korean, or Japanese actually finishes playback."

---

### Segment 4 — 1:45–2:15 | Anti-Hallucination Receipt, Personas & A2P-Aware Design

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 1:45–1:57 | Run scenario `uncertain` (`ko-KR` or `en-US`) and click the **Web / JSON Proof Receipt** link (`/api/calls/{id}/receipt`). Highlight `status: "uncertain"`, `evidence_quote`, and `follow_up_needed: true` | **Hedged Reply → `uncertain` (Never Hallucinated as `confirmed`)** |
| 1:57–2:07 | Switch Persona dropdown from `personal` to `business`. Highlight confidentiality redaction (`[REDACTED]`) when a blocked term like `internal budget` appears | **Personas: `personal` vs `business` (Confidentiality Redaction)** |
| 2:07–2:15 | Point to the `sms_note` field on the JSON receipt card | **US A2P 10DLC-Aware: Web/JSON Receipt First, SMS Optional** |

**Voiceover (~70 words):**
> "When a clerk says 'maybe next Tuesday, I'm not sure,' the anti-hallucination extractor always returns `uncertain` with the exact evidence quote—never a fake confirmation. Switching from the `personal` to the `business` persona enforces crisp tone and actively redacts blocked confidentiality terms like 'internal budget' before they hit the line. And because US A2P 10DLC restricts outbound SMS for new numbers, our Web and JSON Proof Receipt is primary while SMS remains optional."

---

### Segment 5 — 2:15–2:45 | Safety Guards, MIT Repo & Judge Call Instructions

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 2:15–2:28 | Flash terminal/table showing `PreDialGuard`: `911` emergency block, `0120`/`060` toll/premium block, `SIP 480` diagnostic hint, `180s` hard cut, `10 calls/hr` cap, `dry_run=true` default | **Safety First: `0120`/`060`/`911` Block · 3-Min Hard Cut · `dry_run` Default** |
| 2:28–2:38 | Show `pytest -v` green output and `check_live_readiness()` returning boolean status with zero secret values | **100% Offline Testable · Safe Readiness Check** |
| 2:38–2:45 | End card with MIT GitHub URL (`Chris-Chai-Minjae/voice-inquiry-mcp`), quickstart command, and judge test placeholder (`<JUDGE_TEST_NUMBER>`) | **MIT Open Source · `git clone` & Run in 3 Seconds** |

**Voiceover (~68 words):**
> "Every call starts behind `PreDialGuard`. Emergency numbers like 911, premium prefixes like 060, and toll-free 0120 lines are hard-blocked, with a three-minute hard cut, hourly rate limit, and `dry_run=true` by default—zero runaway Twilio bills. Run the full suite offline with one command, or inspect live wiring safely with `check_live_readiness()`. It's MIT-licensed on GitHub—judges can test the sandbox instantly or dial `<JUDGE_TEST_NUMBER>` when enabled. Thanks!"

---

## Backup Timing Notes

- If running **5–10 seconds long**, trim the `ko-KR`/`ja-JP` side-by-side pause in Segment 3 by showing all three badges simultaneously.
- Keep the final end card visible for at least 3 full seconds so judges can read the repo URL.
