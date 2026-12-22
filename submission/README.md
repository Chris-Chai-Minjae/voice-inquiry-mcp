# Hackathon submission assets

Everything to upload to Devpost for the Twilio Voice AI Hackathon, Track 1.

| File | Use |
| --- | --- |
| `devpost.md` | Devpost page copy, section by section |
| `cover.png` | Cover and thumbnail, 3:2, 2400×1600 |
| `gallery-1-architecture.png` | Gallery image 1: tested checks and the realtime judge |
| `gallery-2-call-flow.png` | Gallery image 2: one call from phone menu to receipt |
| `gallery-3-receipts.png` | Gallery image 3: receipts from three LiveKit Cloud calls |
| `gallery-4-console.png` | Gallery image 4: the operator console, annotated |
| `gallery-5-safety.png` | Gallery image 5: what it will not do |
| `gallery-6-judge.png` | Gallery image 6: the judge guide card |
| `judge-guide.pdf` | One-page judge guide, US Letter |
| `console-manual.md` | Operator console quick manual, with screenshots in `console/` |
| `source/` | HTML sources and `render.cjs` that regenerate the images and the PDF |

## Slots to fill

- **Judge test number.** Every file writes it as `<JUDGE_TEST_NUMBER>`. Put the real number only in Devpost's private judging field. Never commit it.
- **Per-call and daily caps.** The Limits section of `site/judge-guide.html` now states 5 minutes per call, 40 calls a day in total, and 3 calls a day per caller number from the code; regenerate `judge-guide.pdf` after any edit.
- **Phone-network status.** Inbound calls over the phone network work: on 2026-12-22 two inbound calls reached the judge line, in both the clerk side was spoken by another AI assistant, the first (14:57 KST) was wrongly turned into uncertain by the old quote check (now fixed), and the second (20:36 KST, version `8ZZTrCHXMuz4`) ended correctly with stock confirmed, hold agreed, the result spoken and the agent ending the call. Outbound calls through Twilio to US numbers, including the loopback test, remain blocked by Twilio error 32203. The status is updated in `devpost.md`, `source/gallery-1-architecture.html`, `source/architecture.html`, `source/gallery-6-judge.html`, `site/index.html`, `site/judge-guide.html` and the README.
- **Demo video.** `site/index.html` has a placeholder poster in the Demo section. Replace it with the video embed.

## Where the content comes from

- The console screenshots, the call-flow trace in gallery 2 and the receipt on the cover and the site come from the offline sandbox console (`python3 -m voice_inquiry_mcp console`). Anyone can reproduce them without keys.
- Gallery 3 shows three LiveKit Cloud room calls recorded for the demo video. Their quotes and confidence values match the mock store in `src/voice_inquiry_mcp/adapters/sandbox_ivr_agent.py` and the extractor. The raw call log stays out of the repo because it records local file paths.

## Regenerate

```bash
npm i -g playwright
NODE_PATH="$(npm root -g)" node submission/source/render.cjs
```

The script uses the installed Chrome. It rewrites the cover, the six gallery images, `console/*.png`, `judge-guide.pdf`, and the site's `og-cover.png` and architecture images.
