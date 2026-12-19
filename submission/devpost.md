# voice-inquiry-mcp

**Tagline (57/60):** Calls stores for you and reports only what the clerk said

## Inspiration

Voice agents sound fine in a browser tab. On a real store line they hit "press 1" menus, talk over hold music, hang up in the middle of a goodbye, and hear "maybe next week" as "in stock." We wanted an agent you could hand an errand to: phone the store, ask the question, and bring back exactly what was said.

## What it does

voice-inquiry-mcp is an MCP server. Any MCP client can give it a store, an item and a question. It places the call and returns a receipt.

- **Gets through phone menus.** It reads each prompt, picks the matching option and presses the digit with RFC 4733 DTMF. Every key press is logged in `ivr_path[]`.
- **Waits out hold music.** It stays silent on hold in English, Korean and Japanese, and speaks again when a person picks up.
- **Takes private notes mid-call.** `whisper_to_call` adds your instruction to the agent's next turn. The note shapes the question and is never read out word for word.
- **Says goodbye before it hangs up.** A three-state courtesy gate blocks the hangup until the farewell has finished playing. If the clerk hangs up first, the call ends cleanly.
- **Reports what it heard.** Each call ends confirmed, denied or uncertain, with the clerk's exact words as evidence. A hedge like "maybe next week" is always uncertain.
- **Tries the next store.** `check_inventory_fallback` calls stores in order and moves on after a no, a SIP 480, a timeout or no answer.
- **Refuses unsafe calls.** Emergency, toll-free and premium numbers are blocked in code. Real calls are off by default and need an allowlist. Each call is capped at 180 seconds, with at most 10 calls an hour.

## How we built it

- **Python 3.11 and Pydantic.** The server, the safety rules, the offline mock store and the operator console need no paid SDKs. The full test suite runs offline.
- **MCP** over stdio and Streamable HTTP (`/mcp`).
- **LiveKit Cloud Agents** for real-time audio. Two pinned workers share one project: `voice-inquiry-mcp`, the caller, and `voice-inquiry-sandbox-ivr`, a mock store with a two-level menu, hold music and a clerk.
- **Twilio Elastic SIP Trunking** for the phone network. The trunk setup and the runbook are in the repo. The live phone-network segment is coming.
- **A zero-build operator console**: HTML, CSS and JavaScript on the Python standard-library HTTP server.
- **A Web/JSON receipt** as the main channel, because US A2P 10DLC rules limit SMS from new numbers. Twilio SMS stays optional.

## Challenges we ran into

- **Hanging up politely.** A "thank you" in the middle of a call is not a goodbye, and sending SIP BYE as soon as speech starts cuts the audio off. The gate waits for playback to finish, then one more second.
- **Not over-reading hedges.** Clerks say "probably," "I'm not sure," "maybe this afternoon." Negation and hedge rules for three languages send all of these to uncertain and keep the quote.
- **Korean 010 mobiles versus 010 international dialing.** Country-aware number handling keeps valid local calls open and the emergency and toll-free blocks closed.

## Accomplishments that we're proud of

- Three end-to-end calls over LiveKit Cloud rooms: English (confirmed), Korean (uncertain) and Japanese (denied), each with the courtesy gate verified.
- Every safety rule lives in tested code, not in a prompt.
- Judges can clone the repo and run the full flow offline, with no keys.

## What we learned

- **Base each rule on something the code can check.** The courtesy gate trusts finished playback rather than a "thank you" in the text, and a result stands only on the clerk's own words in the transcript.
- **Get reviewed early, and by someone else.** Our first code review, before any live call, rated hedge handling as a P0 bug. Later, an independent review found a path traversal through persona file names and an SMS webhook that accepted requests when its auth token was missing. Both now fail closed and have regression tests.
- **Live calls find bugs unit tests miss.** During live LiveKit Cloud room tests, a store menu said "Press 2 to speak with product staff," and the navigator, which only knew "press N for ...", fell back to 0. It now reads both. That prompt is a regression test.

## What's next

- Verified language packs for es-ES, fr-FR and de-DE.
- Optional SQLite storage for receipts.
- An Android local-SIM companion for store lines that only take domestic calls.
- Hold-music detection from audio, next to the transcript rules.

## Built with

python, pydantic, pytest, livekit, twilio, model-context-protocol, html, css, javascript

## Try it

- **Repository (MIT):** https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp
- **Project page:** https://chris-chai-minjae.github.io/voice-inquiry-mcp/
- **Judge line (coming):** dial `<JUDGE_TEST_NUMBER>` and play the store clerk. The AI plays the customer, asks about an item and reads its result back in one sentence. Guide: https://chris-chai-minjae.github.io/voice-inquiry-mcp/judge-guide.html (one-page PDF: `submission/judge-guide.pdf`).
- **Offline, no keys:**

```bash
git clone https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp.git
cd voice-inquiry-mcp
python3 -m pip install -e ".[dev]"
python3 -m pytest -q
PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765
```
