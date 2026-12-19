/* Run after tests/tidbit_loading_fixture.py. Real server-produced fragments, delayed as a background stream. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.ARCHER_TEST_BROWSER || 'C:/Program Files/Google/Chrome/Application/chrome.exe' });
  const output = path.resolve('screenshots/tidbit-loading-check');
  try {
    for (const width of [1440, 768, 390]) {
      for (const name of ['dune', 'skins', 'zendaya']) {
        const fixture = JSON.parse(fs.readFileSync(path.join(output, `${name}.json`), 'utf8'));
        const page = await browser.newPage({ viewport: { width, height: 900 } });
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.addInitScript(({events}) => {
          const native = window.fetch.bind(window);
          window.fetch = (input, options) => {
            if (!String(input).includes('/api/tidbit/')) return native(input, options);
            window.tidbitFetchState = document.readyState;
            const encoder = new TextEncoder();
            return Promise.resolve(new Response(new ReadableStream({ start(controller) {
              // Let the test observe and capture each phase before advancing the stream.
              let index = 0;
              window.advanceTidbit = () => {
                controller.enqueue(encoder.encode(JSON.stringify(events[index++]) + '\n'));
                if (index === events.length) controller.close();
              };
            }}), { headers: { 'Content-Type': 'application/x-ndjson' } }));
          };
        }, { events: fixture.events });
        await page.route('**/*', route => {
          const url = new URL(route.request().url());
          if (url.pathname === '/search') return route.fulfill({ contentType: 'text/html', body: fixture.document });
          if (url.pathname.startsWith('/static/')) {
            const file = path.resolve('src/archer/static', url.pathname.slice(8));
            if (fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({ path: file });
          }
          if (url.pathname.includes('fixture-art')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 300"><rect width="200" height="300" fill="#526d67"/></svg>' });
          return route.fulfill({ status: 404, body: '' });
        });
        await page.goto('https://fixture.test/search', { waitUntil: 'load' });
        await page.locator('[data-tidbit-run]').waitFor();
        await page.waitForFunction(() => typeof window.advanceTidbit === 'function');
        assert.equal(await page.evaluate(() => window.tidbitFetchState), 'complete');
        assert.ok(await page.locator('.results .result').count());
        await page.evaluate(() => { window.originalResult = document.querySelector('.results .result'); });
        await page.locator('[data-tidbit-run]').screenshot({ path: path.join(output, `${name}-${width}-skeleton.png`) });
        for (const event of fixture.events.slice(0, -1)) await page.evaluate(() => window.advanceTidbit());
        await page.locator('[data-tidbit-run][data-identity-ready]').waitFor({ timeout: 8000 });
        if (name === 'dune') {
          await page.locator('[data-tidbit-ready="fact:Runtime"]').waitFor();
          await page.evaluate(() => { window.originalRuntime = document.querySelector('[data-tidbit-ready="fact:Runtime"]'); });
          await page.locator('[data-tidbit-run]').screenshot({ path: path.join(output, `${name}-${width}-partial.png`) });
        }
        await page.locator('.results .result').first().scrollIntoViewIfNeeded();
        await page.evaluate(() => window.advanceTidbit());
        await page.locator('[data-tidbit-run]').waitFor({ state: 'detached', timeout: 12000 });
        assert.equal(await page.evaluate(() => window.originalResult === document.querySelector('.results .result')), true);
        if (name === 'dune') assert.equal(await page.evaluate(() => window.originalRuntime === document.querySelector('[data-tidbit-ready="fact:Runtime"]')), true);
        await page.locator('.hero-entity.entity-tidbit').waitFor();
        await page.locator('.hero-entity.entity-tidbit').screenshot({ path: path.join(output, `${name}-${width}-final.png`) });
        assert.deepEqual(errors, []);
        console.log(`${name} ${width}: completed navigation, partial delivery and preserved web result`);
        await page.close();
      }
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
