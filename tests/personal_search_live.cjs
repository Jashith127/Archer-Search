const { chromium } = require('playwright');
const base = process.env.ARCHER_TEST_URL;
const samples = process.env.ARCHER_QUERIES ? process.env.ARCHER_QUERIES.split(',') : ['python pathlib rename', 'mercedes amg f1', 'californication',
  'green screen key premiere pro', 'jaguar speed', 'monaco gp', 'powershell get childitem',
  'deepseek v4 pro 0813 vs glm 5.3', 'github', 'chatgpt', 'weather radar explained', 'rust borrow checker error',
  'best mechanical keyboard switches', 'how to fix a leaking tap', 'python asyncio timeout', 'windows 11 startup apps'];
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.ARCHER_TEST_BROWSER });
  try {
    const page = await browser.newPage();
    const seen = [];
    // Stamp the first painted frame that holds a result link; a click trial only retries every 500 ms.
    await page.addInitScript(() => {
      const look = () => {
        if (document.querySelector('[data-result] .result-title a[href]')?.getClientRects().length)
          window.linkAt = Math.round(performance.now());
        else requestAnimationFrame(look);
      };
      requestAnimationFrame(look);
    });
    for (const q of samples) {
      const href = `${base}/search?q=${encodeURIComponent(q)}`;
      await page.goto(href, { waitUntil: 'commit', timeout: 15000 });
      const link = page.locator('[data-result] .result-title a[href]').first();
      const observation = { q };
      try {
        await link.click({ trial: true, timeout: 6500 });
        observation.ms = await page.evaluate(() => window.linkAt ?? Math.round(performance.now()));
        observation.first = await link.getAttribute('href');
        await page.waitForLoadState('domcontentloaded').catch(() => {});
        observation.card = await page.locator('main .hero-title').first().getAttribute('title', { timeout: 1500 }).catch(() => null);
      } catch {
        observation.status = await page.locator('main .notice, main .empty').first()
          .innerText({ timeout: 1000 }).catch(() => 'Timed out waiting for a useful link');
      }
      console.log(JSON.stringify(observation));
      seen.push(observation);
      await page.waitForTimeout(4000);
    }
    const times = seen.filter(o => o.ms !== undefined).map(o => o.ms).sort((a, b) => a - b);
    const at = p => times[Math.max(0, Math.ceil(p * times.length) - 1)];
    console.log(JSON.stringify({ samples: seen.length, withLinks: times.length, withinOneSecond: times.filter(t => t <= 1000).length,
      p50: at(0.5), p95: at(0.95), worst: times.at(-1) }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
