/* Run against tests/companion_browser_server.py, which uses throwaway settings. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const version = fs.readFileSync(path.join(__dirname, '..', 'pyproject.toml'), 'utf8').match(/^version\s*=\s*"([^"]+)"/m)[1];

(async () => {
  const base = process.env.ARCHER_HOME_TEST_URL || 'http://127.0.0.1:4790';
  const browser = await chromium.launch({ executablePath: process.env.ARCHER_TEST_BROWSER });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    // Overview is the first pane, now a two-column bento. Start page is its second layer.
    await page.goto(`${base}/app`);
    const overview = page.locator('[data-overview-view="overview"]');
    const pane = page.locator('[data-overview-view="start-page"]');
    await overview.waitFor();
    const nav = page.locator('.c-nav');
    assert.equal(await nav.getByRole('link', { name: 'Home', exact: true }).count(), 0);
    assert.equal(await nav.getByRole('link', { name: 'Customize Home', exact: true }).count(), 0);
    const overviewLink = nav.locator('[data-nav="overview"]');
    assert.equal((await overviewLink.innerText()).trim(), 'Overview');
    assert.equal(await overviewLink.getAttribute('aria-current'), 'true');
    await page.locator('.ov-bento').waitFor();
    assert.equal(await page.locator('.ov-bento > .ov-col').count(), 2);
    assert.equal(await page.locator('.ov-start').count(), 1);
    await page.getByRole('heading', { name: 'Search path' }).waitFor();
    await page.getByRole('heading', { name: 'AI use today' }).waitFor();
    await page.getByRole('heading', { name: 'On this PC' }).waitFor();
    assert.ok(await pane.isHidden(), 'Start page layer starts hidden');

    // Both bento columns end on the same bottom edge, with each column's last card flexed.
    const bottoms = await page.evaluate(() => [...document.querySelectorAll('.ov-bento > .ov-col')].map(col => {
      const last = col.lastElementChild;
      return { bottom: last.getBoundingClientRect().bottom, height: last.getBoundingClientRect().height };
    }));
    assert.ok(Math.abs(bottoms[0].bottom - bottoms[1].bottom) <= 1.5,
      `columns should share a bottom edge: ${JSON.stringify(bottoms)}`);
    assert.ok(bottoms[0].height > 80 && bottoms[1].height > 80);

    const preview = page.frameLocator('iframe[data-home-frame]');
    const savebar = page.locator('[data-savebar]');
    const save = savebar.getByRole('button', { name: 'Save changes' });
    const savedStatus = pane.getByText('Home settings saved.', { exact: true });

    // The companion's settings search indexes the nested Start page layer and opens it.
    const find = page.locator('[data-find-input]');
    await find.fill('Background');
    const hit = page.locator('[data-find-list] li', { hasText: 'Start page' }).first();
    await hit.waitFor();
    await hit.click();
    await pane.waitFor({ state: 'visible' });
    assert.equal(new URL(page.url()).hash, '#overview/start-page');
    assert.ok(await overview.isHidden());
    assert.equal(await overviewLink.getAttribute('aria-current'), 'true');

    // Back to Overview, then into Start page through the link card.
    await pane.locator('.c-home-back').click();
    await overview.waitFor({ state: 'visible' });
    assert.equal(new URL(page.url()).hash, '#overview');
    await page.locator('.ov-start').click();
    await pane.waitFor({ state: 'visible' });
    assert.equal(new URL(page.url()).hash, '#overview/start-page');

    // Start page: illustrated mode cards, visual background swatches, switches, text fields.
    await pane.locator('[data-home-controls]:enabled').waitFor();
    await preview.getByRole('radio', { name: 'Search' }).waitFor();
    assert.equal(await pane.locator('.c-home-mode').count(), 3);
    assert.equal(await pane.locator('.c-home-bg').count(), 4);
    assert.equal(await pane.locator('select').count(), 0);
    assert.equal(await pane.locator('.c-switch[role="switch"]').count(), 3);
    assert.ok(await pane.locator('[data-home-color]').isHidden());
    assert.ok(await pane.locator('[data-home-upload]').isHidden());
    assert.ok(await savebar.isHidden());
    await pane.getByLabel('Greeting', { exact: true }).fill('Discard this');
    await savebar.getByRole('button', { name: 'Discard' }).click();
    assert.equal(await pane.getByLabel('Greeting', { exact: true }).inputValue(), '');
    assert.ok(await savebar.isHidden());

    // Live preview follows the draft before saving.
    await preview.getByRole('radio', { name: 'AI Mode' }).click();
    await preview.getByPlaceholder('Ask Archer anything').waitFor();
    await pane.locator('.c-home-mode', { has: page.locator('input[value="search"]') }).click();
    assert.ok(await pane.locator('input[name="mode"][value="search"]').isChecked());
    await preview.getByPlaceholder('Search the web privately').waitFor();
    assert.ok(await preview.locator('.home-modes').isHidden());

    await pane.locator('.c-home-bg', { has: page.locator('input[value="color"]') }).click();
    await pane.locator('[data-home-color]').waitFor({ state: 'visible' });
    assert.ok(await pane.locator('[data-home-upload]').isHidden());
    await pane.locator('#home-color').fill('#d6dbd1');
    assert.equal((await pane.locator('[data-home-color-value]').innerText()).trim(), '#D6DBD1');
    await preview.locator('body.home-light-color').waitFor();
    await pane.getByLabel('Greeting', { exact: true }).fill('Welcome to my Home');
    await pane.getByLabel('Secondary text').fill('Look something up');
    await preview.getByRole('heading', { name: 'Welcome to my Home Look something up' }).waitFor();

    const showGreeting = pane.getByRole('switch', { name: 'Show greeting' });
    await showGreeting.uncheck();
    await preview.locator('.home-greeting').waitFor({ state: 'hidden' });
    await showGreeting.check();
    await pane.getByRole('switch', { name: 'Show Archer logo' }).uncheck();
    await pane.getByRole('switch', { name: 'Animate bottom dots' }).uncheck();
    await preview.locator('.home-logo').waitFor({ state: 'hidden' });
    await preview.locator('.home-field').first().waitFor({ state: 'hidden' });

    // Uploaded wallpaper feeds both photo and dot treatments.
    const png = await page.evaluate(() => {
      const canvas = document.createElement('canvas');
      canvas.width = 240;
      canvas.height = 120;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#35502c';
      ctx.fillRect(0, 0, 240, 120);
      ctx.fillStyle = '#e3ae68';
      ctx.fillRect(35, 25, 170, 70);
      return canvas.toDataURL().split(',')[1];
    });
    await pane.locator('.c-home-bg', { has: page.locator('input[value="photo"]') }).click();
    await pane.locator('[data-home-upload]').waitFor({ state: 'visible' });
    assert.ok(await save.isDisabled());
    await pane.locator('input[name="file"]').setInputFiles({
      name: 'wallpaper.png', mimeType: 'image/png', buffer: Buffer.from(png, 'base64'),
    });
    await preview.locator('.home-wallpaper img[src^="data:"]').waitFor();
    await pane.locator('.c-home-bg', { has: page.locator('input[value="dots"]') }).click();
    const dots = preview.locator('.home-wallpaper canvas');
    await dots.waitFor();
    await dots.evaluate(canvas => {
      if (!canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data.some(x => x > 0)) {
        throw new Error('The dot wallpaper canvas is empty');
      }
    });
    await pane.locator('.c-home-mode', { has: page.locator('input[value="ai"]') }).click();
    await save.click();
    await savedStatus.waitFor();

    // Reload onto the Start page layer: saved values load in the form and preview.
    await page.reload();
    await pane.locator('[data-home-controls]:enabled').waitFor();
    assert.equal(new URL(page.url()).hash, '#overview/start-page');
    assert.ok(await pane.locator('input[name="background"][value="dots"]').isChecked());
    assert.ok(await pane.locator('input[name="mode"][value="ai"]').isChecked());
    assert.equal(await pane.getByLabel('Greeting', { exact: true }).inputValue(), 'Welcome to my Home');
    assert.ok(await pane.getByRole('button', { name: 'Remove image' }).isVisible());
    await preview.locator('.home-wallpaper[data-style="dots"] canvas').waitFor();

    // Saved Home behaviour in a real page.
    const home = await context.newPage();
    await home.goto(base);
    await home.locator('.home-wallpaper[data-style=dots] canvas').waitFor();
    await home.getByRole('heading', { name: 'Welcome to my Home Look something up' }).waitFor();
    const field = home.getByRole('combobox', { name: 'Ask Archer' });
    await field.waitFor();
    assert.ok(await home.locator('.home-modes').isHidden());
    assert.equal(await home.locator('[data-home-try], .home-try, .home-chip').count(), 0);
    await home.route('**/ai?q=*', route => route.fulfill({ body: 'AI destination' }));
    await field.fill('A test question');
    await Promise.all([home.waitForURL('**/ai?q=*'), field.press('Enter')]);
    await home.close();

    // Save a dark colour look with both modes for the clean viewport screenshots.
    await pane.locator('[data-home-reset]').click();
    await pane.locator('.c-home-bg', { has: page.locator('input[value="color"]') }).click();
    await pane.locator('#home-color').fill('#172921');
    await pane.getByLabel('Greeting', { exact: true }).fill('Welcome to my Home');
    await pane.getByLabel('Secondary text').fill('Look something up');
    await save.click();
    await savedStatus.waitFor();

    await page.locator('[data-toast]').filter({ hasText: 'Saved and applied.' }).waitFor();
    await page.locator('[data-toast].is-shown').waitFor({ state: 'detached' });

    // Overview screenshots at 1440, 768 and 390.
    await pane.locator('.c-home-back').click();
    await overview.waitFor({ state: 'visible' });
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => { document.querySelector('[data-scroller]')?.scrollTo(0, 0); });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${width}px overview overflow`);
      assert.ok(await page.evaluate(() => {
        const scroller = document.querySelector('[data-scroller]');
        return !scroller || scroller.scrollWidth <= scroller.clientWidth + 1;
      }), `${width}px overview inner overflow`);
      if (width > 640) {
        const footer = page.locator('.c-side-foot');
        assert.equal((await footer.locator('.c-version').innerText()).replace(/\s+/g, ' '), `Archer ${version}`);
        await footer.locator('canvas').evaluate(canvas => {
          const art = canvas.getBoundingClientRect();
          const version = canvas.parentElement.querySelector('.c-version').getBoundingClientRect();
          const setup = canvas.closest('.c-side-foot').querySelector('a').getBoundingClientRect();
          if (!(setup.bottom <= art.top && art.top <= version.top && version.bottom <= art.bottom && version.top < art.top + art.height / 3)) {
            throw new Error('Setup and version are out of order in the sidebar footer');
          }
        });
      }
      if (process.env.ARCHER_HOME_TEST_SHOTS) {
        await page.screenshot({ path: `${process.env.ARCHER_HOME_TEST_SHOTS}/overview-${width}.png` });
      }
    }

    // Start page at the same widths.
    await page.locator('.ov-start').click();
    await pane.waitFor({ state: 'visible' });
    await pane.locator('[data-home-controls]:enabled').waitFor();
    await preview.getByRole('radio', { name: 'AI Mode' }).waitFor();
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => { document.querySelector('[data-scroller]')?.scrollTo(0, 0); });
      await pane.locator('[data-home-controls]:enabled').waitFor();
      assert.ok(await page.evaluate(() => {
        const scroller = document.querySelector('[data-scroller]');
        return document.documentElement.scrollWidth <= innerWidth && (!scroller || scroller.scrollWidth <= scroller.clientWidth + 1);
      }), `${width}px settings overflow`);
      await page.waitForFunction(() => {
        const iframe = document.querySelector('[data-home-frame]');
        const { width, height } = iframe.getBoundingClientRect();
        return Math.abs(width / height - document.documentElement.clientWidth / document.documentElement.clientHeight) < 0.004;
      });
      assert.ok(await preview.locator('html').evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${width}px preview overflow`);
      if (process.env.ARCHER_HOME_TEST_SHOTS) {
        await page.screenshot({ path: `${process.env.ARCHER_HOME_TEST_SHOTS}/start-page-${width}.png` });
      }
    }

    // Restore defaults and save: Home returns to its original layout.
    await pane.locator('[data-home-reset]').click();
    await save.click();
    await savedStatus.waitFor();
    const reset = await context.newPage();
    await reset.goto(base);
    await reset.getByRole('radiogroup').waitFor();
    assert.ok(await reset.locator('.home-logo').isVisible());
    assert.ok(await reset.locator('.home-field').first().isVisible());
    assert.ok(await reset.locator('.home-wallpaper').isHidden());
    await reset.close();

    // Every pane shares the full-width content region on wide windows.
    for (const width of [1920, 2560]) {
      await page.setViewportSize({ width, height: 1000 });
      for (const hash of ['overview', 'overview/start-page', 'search', 'ai', 'personal', 'tidbits', 'startup', 'browser', 'connections', 'data']) {
        await page.evaluate(id => { location.hash = id; }, hash);
        await page.waitForFunction(id => {
          const [pane, layer] = id.split('/');
          const visible = document.querySelector('.c-pane:not([hidden])');
          return visible?.dataset.pane === pane &&
            (pane !== 'overview' || visible.querySelector('[data-overview-view]:not([hidden])')?.dataset.overviewView === (layer || 'overview'));
        }, hash);
        const bounds = await page.evaluate(() => {
          const sheet = document.querySelector('.c-scroll');
          const pane = sheet.querySelector('.c-pane:not([hidden])');
          return { available: sheet.clientWidth, used: pane.getBoundingClientRect().width, overflow: sheet.scrollWidth - sheet.clientWidth };
        });
        assert.ok(bounds.available - bounds.used <= 134 && bounds.overflow <= 1, JSON.stringify({ width, hash, ...bounds }));
        if (process.env.ARCHER_HOME_TEST_SHOTS && ['overview', 'overview/start-page'].includes(hash)) {
          await page.screenshot({ path: process.env.ARCHER_HOME_TEST_SHOTS + '/wide-' + hash.replace('/', '-') + '-' + width + '.png' });
        }
      }
    }

    assert.deepEqual(errors, []);
    console.log('Companion Overview, Start page customizer interaction, persistence, reset and three viewport checks passed.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
