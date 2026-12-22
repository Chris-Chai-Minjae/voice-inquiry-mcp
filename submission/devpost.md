# voice-inquiry-mcp

**Tagline (57/60):** Calls stores for you and reports only what the clerk said

## Inspiration

Voice agents sound fine in a browser tab. On a real store line they hit "press 1" menus, talk over hold music, hang up in the middle of a goodbye, and hear "maybe next week" as "in stock." We wanted an agent you could hand an errand to: phone the store, ask the question, and bring back exactly what was said.

It is for people who need an answer from a store but cannot easily make the call: they have no time for menus and hold music, or they do not share a language with the clerk.

## What it does

voice-inquiry-mcp is an MCP server. Any MCP client can give it a store, an item and a question. It places the call and returns a receipt.

- **Gets through phone menus.** It reads each prompt, picks the matching option and presses the digit with RFC 4733 DTMF. Every key press is logged in `ivr_path[]`.
- **Waits out hold music.** It stays silent on hold in English, Korean and Japanese, and speaks again when a person picks up.
- **Takes private notes mid-call.** `whisper_to_call` adds your instruction to the agent's next turn. The note shapes the question and is never read out word for word.
- **Says goodbye before it hangs up.** The realtime model speaks its own closing summary and goodbye, then calls `finish_call`. If the clerk hangs up first, the call ends cleanly.
- **Reports what it heard.** The realtime model talks to the clerk in its own voice and records the answer with one `record_stock_answer` tool call, together with the clerk's words as evidence. Invalid tool calls, missing answers, errors and timeouts become "uncertain".
- **Tries the next store.** `check_inventory_fallback` calls stores in order and moves on after a no, a SIP 480, a timeout or no answer.
- **Refuses unsafe calls.** Emergency, toll-free and premium numbers are blocked in code. Real calls are off by default and need an allowlist. Each call is capped at 180 seconds, with at most 10 calls an hour.

## How we built it

- **Python 3.11 and Pydantic.** The server, the safety rules, the offline mock store and the operator console need no paid SDKs. The full test suite runs offline.
- **MCP** over stdio and Streamable HTTP (`/mcp`).
- **Twilio Elastic SIP Trunking** carries the phone calls. A Twilio number receives the call and the trunk hands it to LiveKit Cloud over SIP. The trunk setup and the runbook are in the repo. Inbound calls to the judge line work over the phone network. Outbound calls to US numbers are blocked on our Twilio account (error 32203) until it has a business profile.
- **LiveKit Cloud Agents with OpenAI `gpt-realtime-2.1`** for the conversation. The model listens, speaks and records the answer itself, and it can be interrupted. Two pinned workers share one project: `voice-inquiry-mcp`, the caller, and `voice-inquiry-sandbox-ivr`, a mock store with a two-level menu, hold music and a clerk.
- **A zero-build operator console**: HTML, CSS and JavaScript on the Python standard-library HTTP server.
- **A Web/JSON receipt** as the main channel, because US A2P 10DLC rules limit SMS from new numbers. Twilio SMS stays optional.

## Challenges we ran into

- **Hanging up politely.** A "thank you" in the middle of a call is not a goodbye. The realtime model decides when to say its own closing summary and goodbye, then calls `finish_call` to end the call; if the clerk hangs up first, the call ends cleanly.
- **Letting the realtime model judge the answer.** Clerks say "probably," "I'm not sure," "maybe this afternoon." The model carries the honesty rules in its instructions with English, Korean and Japanese examples and records its answer, together with the clerk's words as evidence, in one tool call.
- **Korean 010 mobiles versus 010 international dialing.** Country-aware number handling keeps valid local calls open and the emergency and toll-free blocks closed.

## Accomplishments that we're proud of

- A real inbound phone call, end to end. On December 22, 2026 a call came in to the Twilio number. The agent asked its question, steered the clerk back on topic, recorded "in stock, hold agreed", read the result back and hung up. The clerk in that call was played by another AI assistant. You can hear it in the demo video.
- Three end-to-end calls over LiveKit Cloud rooms: English (confirmed), Korean (uncertain) and Japanese (denied).
- Safety guards and caps live in tested code; the realtime model carries the answer judgment in its instructions.
- Judges can clone the repo and run the full flow offline, with no keys.

## What we learned

- **Base each check on something the code can check.** The realtime model records the answer together with the clerk's words as evidence, and code checks the tool schema and that a clerk turn was recorded rather than relying on word lists.
- **Get reviewed early, and by someone else.** Our first code review, before any live call, rated hedge handling as a P0 bug. Later, an independent review found a path traversal through persona file names and an SMS webhook that accepted requests when its auth token was missing. Both now fail closed and have regression tests.
- **Live calls find bugs unit tests miss.** During live LiveKit Cloud room tests, a store menu said "Press 2 to speak with product staff," and the navigator, which only knew "press N for ...", fell back to 0. It now reads both. That prompt is a regression test.

## What's next

- Verified language packs for es-ES, fr-FR and de-DE.
- Optional SQLite storage for receipts.
- An Android local-SIM companion for store lines that only take domestic calls.
- Hold-music detection from audio, next to the transcript rules.

## Built with

python, pydantic, pytest, twilio, livekit, openai, model-context-protocol, html, css, javascript

## Try it

- **Repository (MIT):** https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp
- **Project page:** https://chris-chai-minjae.github.io/voice-inquiry-mcp/
- **Demo video:** https://www.youtube.com/watch?v=i6iYBPQjk5Q
- **Judge line:** call the number in the judging instructions on Devpost and play the store clerk. The line opens in English and follows your language; 5 minutes per call, 200 calls a day in total and 20 calls a day per caller. Guide: https://chris-chai-minjae.github.io/voice-inquiry-mcp/judge-guide.html (one-page PDF: `submission/judge-guide.pdf`).
- **Offline, no keys:**

```bash
git clone https://github.com/Chris-Chai-Minjae/voice-inquiry-mcp.git
cd voice-inquiry-mcp
python3 -m pip install -e ".[dev]"
python3 -m pytest -q
PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765
```
