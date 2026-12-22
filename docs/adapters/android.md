# Android Local SIM Bridge Adapter (Optional)

In regions where international SIP origination cannot reach domestic toll-free
numbers (for example, calling a Japanese `0120` line from a US Twilio SIP trunk,
which often returns `SIP 480 Temporarily Unavailable`), you can optionally route
calls through a local Android device running an open-source SIM bridge.

## Concept

```mermaid
flowchart LR
    Agent["MCP Client / AI Agent"] --> Server["voice-inquiry-mcp"]
    Server --> Guard["PreDialGuard & finish_call"]
    Guard --> Twilio["Twilio Elastic SIP + LiveKit (Primary)"]
    Guard -. optional fallback .-> Android["Local Android SIM Bridge"]
    Android --> Carrier["Local PSTN Carrier"]
```

## Reference Implementation

- See the MIT-licensed `android-call-agent` pattern for bridging local Android
  telephony audio and DTMF events to an external voice-agent session.
- Any local SIM bridge MUST sit behind the same `PreDialGuard` (emergency
  number block, prefix block, allowlist, 3-minute hard duration cap, no
  auto-redial) and the live outbound realtime session's `finish_call` /
  `_delete_room` hangup path as the Twilio/LiveKit adapter.

## Scope & Safety Notes

- This repository does not bundle carrier credentials, APK binaries, or device
  identifiers.
- Only use local SIM bridging on devices and numbers you own or have explicit
  permission to call.
- Default `VOICE_INQUIRY_DRY_RUN=true` remains enforced unless explicitly
  disabled in your environment.
