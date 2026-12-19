/* Start tests/companion_browser_server.py first. Checks Home shortcuts and the stable composer. */
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const base = process.env.ARCHER_HOME_TEST_URL || 'http://127.0.0.1:4790';
  const browser = await chromium.launch({ executablePath: process.env.ARCHER_TEST_BROWSER });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    // No third-party requests: one host gets an icon, every other host misses.
    await context.route('**/api/favicon/**', route => {
      const host = route.request().url().split('/api/favicon/')[1] || '';
      if (host.startsWith('icon.example')) {
        return route.fulfill({ status: 200, contentType: 'image/svg+xml',
          body: '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" rx="6" fill="#3b82f6"/></svg>' });
      }
      return route.fulfill({ status: 404, body: '' });
    });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    const clearShortcuts = async () => {
      await page.evaluate(async () => {
        const csrf = document.querySelector('main[data-home]')?.dataset.csrf;
        const list = await (await fetch('/api/home/shortcuts', { credentials: 'same-origin' })).json();
        for (let i = (list.shortcuts || []).length - 1; i >= 0; i--) {
          await fetch('/api/home/shortcuts', { method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-Archer-CSRF': csrf },
            body: JSON.stringify({ action: 'remove', index: i }) });
        }
      });
    };

    await page.goto(base);
    await clearShortcuts();
    await page.reload();
    await page.locator('.searchbar--home').waitFor();

    // The composer and its submit hit area stay exactly where they are between Search and AI Mode.
    const box = async selector => {
      const b = await page.locator(selector).boundingBox();
      return { x: Math.round(b.x), y: Math.round(b.y), width: Math.round(b.width), height: Math.round(b.height) };
    };
    assert.equal(await page.locator('[data-home-try], .home-try, .home-chip').count(), 0);
    const searchBoxBefore = await box('.searchbar--home'), goBefore = await box('.searchbar-go');
    await page.locator('[data-home-mode="ai"]').click();
    await page.locator('body.home-ai').waitFor();
    assert.deepEqual(await box('.searchbar--home'), searchBoxBefore, 'composer moved in AI Mode');
    assert.deepEqual(await box('.searchbar-go'), goBefore, 'submit moved in AI Mode');
    assert.equal(await page.locator('[data-home-try], .home-try, .home-chip').count(), 0);
    await page.locator('[data-home-mode="search"]').click();
    await page.locator('body:not(.home-ai)').waitFor();
    assert.deepEqual(await box('.searchbar--home'), searchBoxBefore);
    assert.deepEqual(await box('.searchbar-go'), goBefore);

    assert.equal(await page.getByRole('link', { name: 'Start page' }).count(), 0);
    assert.equal(await page.locator('[data-shortcut-add], [data-shortcut-dialog]').count(), 0);
    const editor = await context.newPage();
    editor.on('pageerror', error => errors.push(error.message));
    await editor.goto(base + '/app');
    await editor.locator('.ov-start').click();
    const preview = editor.frameLocator('[data-home-frame]');
    const dialog = editor.locator('[data-shortcut-dialog]');
    const nameInput = dialog.locator('input[name=name]');
    const urlInput = dialog.locator('input[name=url]');
    const save = dialog.locator('[data-shortcut-save]');
    const addButton = editor.getByRole('button', { name: 'Add shortcut' });
    const addShortcut = async (name, url) => {
      await addButton.click();
      await nameInput.fill(name);
      await urlInput.fill(url);
      await save.click();
      await dialog.waitFor({ state: 'hidden' });
    };

    await addButton.click();
    await save.click();
    await dialog.getByRole('alert').filter({ hasText: 'Enter a web address' }).waitFor();
    await editor.keyboard.press('Escape');
    await dialog.waitFor({ state: 'hidden' });

    await addShortcut('Icon Site', 'icon.example');
    await addShortcut('', 'fallback.example/path');
    await preview.locator('[data-shortcut-name="fallback.example"]').waitFor();
    await page.reload();
    const icon = page.getByRole('link', { name: 'Icon Site' });
    await icon.locator('img').waitFor();
    const fallback = page.getByRole('link', { name: 'fallback.example' });
    assert.equal(await fallback.getAttribute('href'), 'https://fallback.example/path');
    assert.equal(await fallback.locator('.home-shortcut-mark i').count(), 16);

    await editor.getByRole('button', { name: 'Edit fallback.example' }).click();
    assert.equal(await urlInput.inputValue(), 'https://fallback.example/path');
    await nameInput.fill('Edited Site');
    await save.click();
    await preview.locator('[data-shortcut-name="Edited Site"]').waitFor();
    for (let i = 3; i <= 8; i++) await addShortcut('Site ' + i, 'site' + i + '.example');
    await editor.getByText('8 of 8 shortcuts. Remove one to add another.').waitFor();
    assert.ok(await addButton.isHidden());

    await page.reload();
    assert.equal(await page.locator('[data-shortcut]').count(), 8);
    assert.equal(await page.locator('[data-shortcut-add], [data-shortcut-dialog]').count(), 0);
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      const bounds = await page.locator('.home-top').evaluate(header => {
        const items = [...header.querySelectorAll('.home-settings')].map(link => link.getBoundingClientRect());
        return items.map(item => ({ x: item.x, y: item.y, right: item.right }));
      });
      assert.equal(bounds.length, 10);
      assert.ok(bounds.every(item => Math.abs(item.y - bounds[0].y) < 1 && item.x >= 0 && item.right <= width));
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      if (process.env.ARCHER_HOME_TEST_SHOTS) {
        await page.screenshot({ path: process.env.ARCHER_HOME_TEST_SHOTS + '/home-shortcuts-' + width + '.png' });
      }
    }

    await editor.getByRole('button', { name: 'Edit Edited Site' }).click();
    await dialog.getByRole('button', { name: 'Remove' }).click();
    await addButton.waitFor();
    await editor.reload();
    await editor.getByRole('button', { name: 'Edit Site 8' }).waitFor();
    assert.equal(await editor.getByRole('button', { name: 'Edit Edited Site' }).count(), 0);
    await clearShortcuts();
    await page.reload();
    assert.equal(await page.locator('[data-shortcut]').count(), 0);
    assert.deepEqual(errors, []);
    console.log('Home shortcut tiles, dialog edit/add/remove, favicon fallback, max eight and stable composer passed.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
