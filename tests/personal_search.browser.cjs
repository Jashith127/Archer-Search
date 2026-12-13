/* Start personal_search_browser_server.py, then run with Playwright on NODE_PATH.
   ARCHER_BASELINE=1 records the same timings without asserting the repaired behavior. */
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

const base = process.env.ARCHER_TEST_URL || 'http://127.0.0.1:4759';
const queries = ['dune', 'monaco gp', 'super monaco gp', 'monaco circuit', 'weather in Bengaluru'];

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.ARCHER_TEST_BROWSER });
  try {
    const context = await browser.newContext();
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      return ['127.0.0.1', 'localhost'].includes(url.hostname) ? route.continue() : route.abort();
    });
    await context.route('**/api/favicon/chatgpt.com', async route =>
      route.fulfill({ response: await route.fetch({ url: `${base}/static/favicon.svg` }) }));
    const page = await context.newPage();
    if (process.env.ARCHER_FIXTURE_GATE) await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.addInitScript(() => {
      const marks = window.searchMarks = {};
      const observer = new MutationObserver(() => {
        const sample = (key, selector) => {
          const node = document.querySelector(selector);
          if (marks[key] === undefined && node?.getClientRects().length)
            marks[key] = Math.round(performance.now());
        };
        sample('shell', '.serp-wait, .searchbar');
        sample('links', '[data-result] .result-title a[href]');
        sample('cardAt', '.hero-title, .hero-answer');
      });
      observer.observe(document, { childList: true, subtree: true });
      document.addEventListener('DOMContentLoaded', () => { marks.streamEnd = Math.round(performance.now()); });
    });
    for (const q of queries) {
      await page.goto(`${base}/search?q=${encodeURIComponent(q)}`, { waitUntil: 'commit' });
      const link = page.locator('[data-result] .result-title a[href]').first();
      await link.click({ trial: true });
      const interactive = await page.evaluate(() => Math.round(performance.now()));
      const stillStreaming = await page.evaluate(() => document.readyState === 'loading');
      if (q === 'dune' && process.env.ARCHER_FIXTURE_PERSONAL) {
        await link.evaluate(node => node.addEventListener('click', event => event.preventDefault(), { once: true }));
        const recorded = page.waitForRequest(request => request.url().endsWith('/api/history/click'), { timeout: 3000 });
        await link.press('Enter');
        assert.match((await recorded).postDataJSON().url, /Dune_/);
      }
      if (process.env.ARCHER_FIXTURE_GATE && (q === 'dune' || q.startsWith('weather')))
        assert.ok((await page.request.post(`${base}/fixture/release/${encodeURIComponent(q)}`)).ok());
      await page.waitForLoadState('domcontentloaded');
      const card = await page.locator('.hero-title').first().getAttribute('title', { timeout: 800 }).catch(() => null);
      const marks = await page.evaluate(() => ({ ...window.searchMarks, complete: Math.round(performance.now()) }));
      console.log(JSON.stringify({ q, ...marks, interactive, stillStreaming, card, first: await link.getAttribute('href') }));
      if (!process.env.ARCHER_BASELINE) {
        if (q === 'dune' || q.startsWith('weather')) assert.ok(stillStreaming, 'link clickable during enrichment');
        if (q === 'dune' && process.env.ARCHER_FIXTURE_PERSONAL)
          assert.ok(await link.evaluate(node => node === document.activeElement), 'late card preserves keyboard focus');
        if (q === 'monaco gp') assert.equal(card, 'Monaco Grand Prix');
        if (q === 'super monaco gp') assert.equal(card, 'Super Monaco GP');
        if (q === 'monaco circuit') assert.equal(card, 'Circuit de Monaco');
      }
    }
    if (process.env.ARCHER_ACCEPTANCE) {
      const cases = [
        ['british gp', '[data-f1-gp="British Grand Prix"]'],
        ['Andrea Kimi Antonelli', '[data-f1-role="driver"]', 'https://www.formula1.com/en/drivers/kimi-antonelli'],
        ['Lewis Hamilton', '[data-f1-role="driver"]'],
        ['Lewis Carroll', '.hero-entity--person'],
        ['mercedes amg f1', '[data-f1-role="team"]', 'https://www.mercedesamgf1.com/'],
        ['mercedes f1 w11', '.hero-car'],
        ['mercedes', '.hero-entity--org'],
        ['F1', '[data-f1-series] .f1s-drivers'],
        ['Formula One', '[data-f1-series] .f1s-teams'],
        ['F1 film', '.hero-entity--film'],
        ['chatgpt', 'a[href="https://chatgpt.com/"]:has-text("Open ChatGPT")'],
        ['chatgpt api pricing', '.result-title a[href="https://openai.com/api/pricing/"]'],
        ['deepseek', null, process.env.ARCHER_FIXTURE_PERSONAL ? 'https://platform.deepseek.com/' : 'https://www.deepseek.com/'],
        ['deepseek documentation', null, 'https://api-docs.deepseek.com/'],
        ['pokemon scarlet nexus mods', null, 'https://www.nexusmods.com/pokemonscarlet'],
        ['californication', '.hero-song'],
        ['californication album', '.hero-entity--music'],
        ['californication tv series', '.hero-entity--tv'],
      ];
      const navigate = q => page.goto(`${base}/search?q=${encodeURIComponent(q)}`, { waitUntil: 'domcontentloaded' });
      await page.mouse.move(0, 0);
      for (const [q, selector, first] of cases) {
        await navigate(q);
        if (selector) await page.locator(selector).first().waitFor({ state: 'visible', timeout: 6000 });
        if (first) assert.equal(await page.locator('[data-result] .result-title a').first().getAttribute('href'), first, q);
        if (q === 'chatgpt api pricing') assert.equal(await page.getByRole('link', { name: 'Open ChatGPT' }).count(), 0);
        if (q === 'chatgpt') {
          await page.locator('.nav-card-title .badge.has-icon').waitFor();
          assert.match(await page.locator('.nav-card-title img').getAttribute('src'), /favicon\/chatgpt\.com/);
          assert.equal(await page.locator('.nav-card-title .badge').innerText(), '');
        }
        if (q === 'deepseek') {
          const marks = await page.locator('[data-result] .badge .subject-icon').evaluateAll(icons =>
            icons.map(icon => [...icon.children].map(dot => dot.classList.contains('is-lit')).join(',')));
          assert.equal(marks.length, 3);
          for (const width of [1440, 768, 390]) {
            await page.setViewportSize({ width, height: 900 });
            const visible = page.locator('.results > [data-result]:visible');
            const filters = page.locator('.site-options');
            await filters.getByRole('button', { name: /chat\.deepseek/ }).click();
            assert.equal(await visible.count(), 1);
            assert.equal(await visible.locator('.result-title a').getAttribute('href'), 'https://chat.deepseek.com/');
            await filters.getByRole('button', { name: /All sites/ }).click();
            assert.equal(await visible.count(), 3);
            assert.ok(await page.locator('[data-ai-mode=research]').isVisible());
            assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
          }
          if (process.env.ARCHER_FIXTURE_PERSONAL) {
            const shortcut = page.locator('.return-link a');
            await shortcut.evaluate(a => a.addEventListener('click', e => e.preventDefault(), { once: true }));
            const logged = page.waitForRequest(r => r.url().endsWith('/api/history/click'), { timeout: 3000 });
            await shortcut.click();
            assert.equal((await logged).postDataJSON().url, 'https://platform.deepseek.com/');
          }
          await page.setViewportSize({ width: 1280, height: 720 });
          assert.equal(new Set(marks).size, marks.length, 'different subjects sharing D have distinct marks');
        }
        if (q === 'pokemon scarlet nexus mods')
          assert.equal(await page.locator('.result-thumb img').getAttribute('src'), 'https://images.example/mods.png');
        if (q === 'F1') {
          await page.locator('.f1s-last', { hasText: 'Monaco Grand Prix' }).waitFor();
          assert.ok(await page.locator('.f1s-last .f1-step--1').count(), 'latest completed race includes a winner');
          assert.match(await page.locator('.f1s-drivers .f1s-rows strong').first().innerText(), /\d/);
        }
        console.log(`PASS ${q}`);
      }
      await page.route('**/api/f1/season', async route => {
        const response = await route.fetch();
        const season = await response.json();
        await route.fulfill({ json: { ...season, drivers: [], last: { ...season.last, podium: [] } } });
      });
      await navigate('F1');
      await page.locator('.f1s-teams').waitFor();
      await page.locator('.f1s-last', { hasText: 'Podium unavailable' }).waitFor();
      assert.equal(await page.locator('.f1s-drivers').count(), 0);
      await page.unroute('**/api/f1/season');
      if (process.env.ARCHER_SHOTS) {
        for (const width of [1440, 768, 390]) {
          await page.setViewportSize({ width, height: 900 });
          for (const q of ['chatgpt', 'monaco gp', 'californication']) {
            await navigate(q);
            await page.locator('.hero-title').first().waitFor();
            assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), q);
            await page.screenshot({ path: path.join(process.env.ARCHER_SHOTS, `${width}-${q.replaceAll(' ', '-')}.png`) });
          }
        }
      }
      await page.setViewportSize({ width: 1440, height: 900 });
      await navigate('californication');
      const track = 'https://open.spotify.com/track/1234567890ABCDEFGHIJKL';
      await page.route(track, route => route.fulfill({ body: 'Fixture track destination' }));
      await page.getByRole('link', { name: 'Play on Spotify' }).click();
      await page.waitForURL(track);
      await page.goBack({ waitUntil: 'domcontentloaded' });
      await page.getByRole('link', { name: /^Album/ }).click();
      await page.locator('.hero-title[title="Californication (album)"]').waitFor();
      await page.getByRole('link', { name: 'Song', exact: true }).click();
      await page.locator('.hero-song').waitFor();
      await page.goBack({ waitUntil: 'domcontentloaded' });
      await page.locator('.hero-title[title="Californication (album)"]').waitFor();
      if (process.env.ARCHER_AI_FIXTURE) {
        await navigate('green screen key premiere pro');
        assert.equal(await page.locator('.ai-block').count(), 0);
        const started = await page.evaluate(() => performance.now());
        await page.locator('[data-ai-mode=balanced]').click();
        await page.locator('.ai-block--summary strong', { hasText: 'Ultra Key' }).waitFor();
        const firstText = await page.evaluate(start => Math.round(performance.now() - start), started);
        await page.locator('.ai-block--steps strong', { hasText: 'Key Color' }).waitFor();
        assert.equal(await page.locator('.ai-block--summary em').innerText(), 'Premiere Pro');
        assert.doesNotMatch(await page.locator('.ai-block--summary').innerText(), /\*|\[S\d/);
        if (process.env.ARCHER_SHOTS) await page.screenshot({ path: path.join(process.env.ARCHER_SHOTS, 'ai-answer.png') });
        await page.locator('#ai-search[data-stage=complete]').waitFor();
        const complete = await page.evaluate(start => Math.round(performance.now() - start), started);
        console.log(JSON.stringify({ ai: 'procedure fixture', firstText, complete }));
        await navigate('deepseek v4 pro 0813 vs glm 5.3');
        await page.locator('[data-ai-mode=balanced]').click();
        await page.locator('#ai-search[data-stage=complete]').waitFor();
        assert.match(await page.locator('.ai-block--summary').innerText(), /0813.*GLM-5\.3/);
        await page.getByText('No API pricing was available for the DeepSeek snapshot.').waitFor({ state: 'attached' });
        await navigate('jaguar speed');
        await page.locator('[data-ai-mode=balanced]').click();
        await page.locator('#ai-search[data-stage=complete]').waitFor();
        assert.match(await page.locator('.ai-block--summary').innerText(), /sprinter.*car/);
        console.log('PASS versioned comparison and ambiguous AI fixtures');
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
