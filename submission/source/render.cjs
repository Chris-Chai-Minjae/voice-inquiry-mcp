// Re-render the submission images and the judge guide PDF from the HTML sources.
// Needs Node 18+ and Playwright (`npm i -g playwright`); uses the installed Chrome.
//   node submission/source/render.cjs
// If Playwright is installed globally, run with NODE_PATH="$(npm root -g)".
const path = require('path');
const { pathToFileURL } = require('url');
const { chromium } = require('playwright');

const here = __dirname;
const sub = path.resolve(here, '..');
const site = path.resolve(here, '../../site');
const url = (f) => pathToFileURL(path.join(here, f)).href;
// Links printed into the PDF must point at the public site, never at this machine.
const PUBLIC_GUIDE = 'https://chris-chai-minjae.github.io/voice-inquiry-mcp/judge-guide.html';

const images = [
  ['devpost-cover.html', path.join(sub, 'cover.png')],
  ['gallery-1-architecture.html', path.join(sub, 'gallery-1-architecture.png')],
  ['gallery-2-call-flow.html', path.join(sub, 'gallery-2-call-flow.png')],
  ['gallery-3-receipts.html', path.join(sub, 'gallery-3-receipts.png')],
  ['gallery-4-console.html', path.join(sub, 'gallery-4-console.png')],
  ['gallery-5-safety.html', path.join(sub, 'gallery-5-safety.png')],
  ['gallery-6-judge.html', path.join(sub, 'gallery-6-judge.png')],
];

(async () => {
  const browser = await chromium.launch({ channel: 'chrome' });
  const shot = async (file, out, { w = 1200, h = 800, dpr = 2, scheme = 'light' } = {}) => {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: dpr, colorScheme: scheme });
    const page = await ctx.newPage();
    await page.goto(url(file));
    await page.waitForTimeout(200);
    await page.screenshot({ path: out });
    await ctx.close();
    console.log(path.relative(process.cwd(), out));
  };

  // Devpost cover and gallery: 1200 x 800 CSS px at 2x (3:2), light.
  for (const [file, out] of images) await shot(file, out);
  // Social preview for the site, 1x.
  await shot('devpost-cover.html', path.join(site, 'assets/og-cover.png'), { dpr: 1 });
  // README architecture image pair.
  for (const scheme of ['light', 'dark']) {
    await shot('architecture.html', path.join(site, `assets/architecture-${scheme}.png`), { h: 520, scheme });
  }

  // Operator console manual: the annotated overview and four close-ups.
  {
    const ctx = await browser.newContext({ viewport: { width: 1200, height: 900 }, deviceScaleFactor: 2, colorScheme: 'light' });
    const page = await ctx.newPage();
    await page.goto(url('console-manual.html'));
    await page.waitForTimeout(200);
    const names = ['overview', '1-start', '2-whisper', '3-keypad', '4-receipt'];
    const shots = await page.locator('.shot').all();
    for (let i = 0; i < names.length; i++) {
      const out = path.join(sub, 'console', `${names[i]}.png`);
      await shots[i].screenshot({ path: out });
      console.log(path.relative(process.cwd(), out));
    }
    await ctx.close();
  }

  // Judge guide: one US Letter page, printed from the site page.
  {
    const ctx = await browser.newContext({ colorScheme: 'light' });
    const page = await ctx.newPage();
    await page.goto(pathToFileURL(path.join(site, 'judge-guide.html')).href);
    await page.evaluate((base) => {
      for (const a of document.querySelectorAll('a[href]')) a.href = new URL(a.getAttribute('href'), base).href;
    }, PUBLIC_GUIDE);
    await page.emulateMedia({ media: 'print', colorScheme: 'light' });
    const out = path.join(sub, 'judge-guide.pdf');
    await page.pdf({ path: out, format: 'Letter', printBackground: true, preferCSSPageSize: true });
    console.log(path.relative(process.cwd(), out));
    await ctx.close();
  }
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
