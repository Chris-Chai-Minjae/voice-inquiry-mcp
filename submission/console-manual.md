# Operator console quick manual

The console runs on localhost with no build step, and sandbox calls cost nothing. The screenshots below are real captures of the sandbox console; the store number in them is a fictional 555 number.

```bash
PYTHONPATH=src python3 -m voice_inquiry_mcp console --port 8765
# open http://127.0.0.1:8765 · add --bearer-token to bind beyond loopback
```

![Operator console after a confirmed sandbox call, with four numbered areas: start form, live whisper, DTMF keypad and proof receipt](console/overview.png)

## 1. Start an inquiry

- **Item to check**, the caller and callee languages
- **Persona**: `personal` or `business`
- **Scenario**: `confirmed`, `denied`, `uncertain` or `sip_480`
- An optional first whisper

Press **Run Sandbox Inquiry**. Live Call State fills in the menu path and the transcript as the call runs.

![Start Sandbox Inquiry form with item, languages, persona, scenario and an optional whisper](console/1-start.png)

## 2. Send a whisper

Type a private instruction and press **Queue**. The badge moves from `queued` to `injected` to `consumed`.

The agent uses the note in its next turn. The note itself is never read out word for word.

![Live Whisper panel with the instruction "Ask if they can hold one for 2 hours." marked consumed](console/2-whisper.png)

## 3. Use the keypad

Press a digit to send a DTMF tone yourself (RFC 4733). It is added to the menu path with the reason "Operator keypad". Use it when a store menu is one the navigator does not recognize.

![Manual DTMF keypad with digits 0 to 9, star and pound](console/3-keypad.png)

## 4. Read the receipt

- Status: confirmed, denied or uncertain
- **Etiquette Verified** when the goodbye played in full
- The clerk's exact words, plus a copy labeled with the result in English. The offline sandbox labels the quote; it does not translate it
- Confidence, and **Open Receipt JSON** for `/api/calls/{id}/receipt`

![Receipt for a Korean call marked uncertain. The evidence quote is in Korean; the translated-quote field shows the same Korean quote with the label "Uncertain / needs follow-up"](console/4-receipt.png)
