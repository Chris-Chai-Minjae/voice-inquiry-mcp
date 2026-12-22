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
- **Per-call and daily caps.** They appear in one place only: the Limits section of `site/judge-guide.html`, marked with a `FILL HERE` comment. After filling, regenerate `judge-guide.pdf`.
- **Phone-network status.** The PSTN path and the judge line are marked as coming in `devpost.md`, `source/gallery-1-architecture.html`, `source/architecture.html`, `source/gallery-6-judge.html`, `site/index.html`, `site/judge-guide.html` and the README. Update them after a real PSTN call is verified.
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
