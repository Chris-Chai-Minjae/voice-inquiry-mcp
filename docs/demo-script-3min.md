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
| 0:20–0:38 | Show the `README.md` architecture diagram, highlighting the guards and the realtime judge: `PreDialGuard` -> `IvrNavigator` -> `HoldDetector` -> `WhisperManager` -> realtime model with `record_stock_answer` | **"Realtime model in its own voice, thin code checks around it."** |
| 0:38–0:55 | Pan down to the optional adapter layer (`Twilio Elastic SIP + LiveKit Cloud` with pinned `agent_name`, plus a quick callout to `docs/adapters/android.md` for local SIM bridging) | **MCP (`stdio` / `/mcp`) + Twilio Elastic SIP + LiveKit · Optional Android local-SIM bridge** |

**Voiceover (~80 words):**
> "Instead of chasing small talk, voice-inquiry-mcp handles the hard work of real phone calls behind a standard MCP server. Every call flows through Twilio Elastic SIP and LiveKit Cloud—with pinned agent names so workers never collide—and an optional Android local-SIM bridge concept for regions where domestic mobile lines matter. The realtime model handles the clerk conversation in its own voice, while code keeps the phone-menu, hold, private notes and safety checks."

---

### Segment 3 — 0:55–1:45 | PSTN Placeholder + Live Console & LiveKit Cloud Call Audio (ARS -> Hold -> Whisper -> Etiquette)

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 0:55–1:03 | Explicit **PSTN Dial-In Placeholder** card (notes Twilio credentials pending; live call below uses real LiveKit Cloud WebRTC audio) | **PLACEHOLDER: PSTN Dial-In (Replace After Twilio Access)** |
| 1:03–1:18 | Live Operator Console (`127.0.0.1:8765`) + **real LiveKit Cloud WebRTC call audio** (`en-US`, `confirmed`): 2-stage ARS DTMF `1 → 2` (dual-tone + RFC 4733) | **2-Stage ARS: DTMF `1 → 2` (RFC 4733 + LiveKit Audio)** |
| 1:18–1:30 | Zoom into `ivr_path[]` (`1 → 2`) and `[HOLD] agent speech suppressed while waiting` with real hold music followed by human pickup resume | **Hold-Music Detector → Auto-Resume on Human Pickup** |
| 1:30–1:45 | Highlight Live Whisper (`queued → injected → consumed`, zero verbatim leak) and the realtime judge's own closing summary and goodbye | **Live Whisper (Zero Leak) + Realtime Closing Summary** |

**Voiceover (~115 words):**
> "Note that the PSTN dial-in slot is marked as a placeholder until Twilio credentials are attached—so right now you're hearing real end-to-end audio recorded from our LiveKit Cloud WebRTC rooms. The IVR navigator clears a two-stage ARS menu using RFC 4733 DTMF digits: one, then two—including a real fix for 'press two to speak with staff' prompts caught during live testing. When hold music plays, the Hold Detector suppresses agent speech and resumes on human pickup. Mid-call, a private Live Whisper is injected without leaking verbatim. At the end, the realtime model speaks its own closing summary and goodbye."

---

### Segment 4 — 1:45–2:15 | Realtime Stock Answer, Personas & A2P-Aware Design

| Time | Visual / Shot | On-Screen Callout |
| --- | --- | --- |
| 1:45–1:57 | Run scenario `uncertain` (`ko-KR` or `en-US`) and click the **Web / JSON Proof Receipt** link (`/api/calls/{id}/receipt`). Highlight `status: "uncertain"`, `evidence_quote`, and `follow_up_needed: true` | **Realtime tool call records the clerk's words as evidence** |
| 1:57–2:07 | Switch Persona dropdown from `personal` to `business`. Highlight confidentiality redaction (`[REDACTED]`) when a blocked term like `internal budget` appears | **Personas: `personal` vs `business` (Confidentiality Redaction)** |
| 2:07–2:15 | Point to the `sms_note` field on the JSON receipt card | **US A2P 10DLC-Aware: Web/JSON Receipt First, SMS Optional** |

**Voiceover (~70 words):**
> "When a clerk says 'maybe next Tuesday, I'm not sure,' the realtime model carries the honesty rules in its instructions and records its answer with one `record_stock_answer` tool call, together with the clerk's words as evidence; invalid tool calls, missing answers, errors and timeouts become `uncertain`. Switching from the `personal` to the `business` persona enforces crisp tone and actively redacts blocked confidentiality terms like 'internal budget' before they hit the line. And because US A2P 10DLC restricts outbound SMS for new numbers, our Web and JSON Proof Receipt is primary while SMS remains optional."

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
