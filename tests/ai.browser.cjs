/* Start ai_browser_server.py first. All sources, images and model outputs are offline fixtures. */
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const path = require('node:path');

// The answer mode is a menu in the search bar (or in AI Mode's top bar): open it, then choose.
const chooseMode = async (page, key) => {
  if (await page.locator('[data-mode-menu]').isHidden()) await page.locator('[data-mode-trigger]').click();
  await page.locator(`[data-mode-menu] [data-ai-mode=${key}]`).click();
};

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.ARCHER_TEST_BROWSER || 'C:/Program Files/Google/Chrome/Application/chrome.exe' });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1050 } });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  let paid = 0;
  page.on('request', r => { if (r.method() === 'POST' && r.url().endsWith('/api/ai/runs')) paid++; });
  const url = 'http://127.0.0.1:4749/search?q=compare+loan+repayment+options';
  const turn = page.locator('.ai-turn').last();
  try {
    // Classic shows one quiet prompt; nothing is generated until a click and consent.
    await page.goto(url);
    assert.equal(paid, 0);
    await page.locator('[data-ai-prompt]').waitFor();
    await chooseMode(page, 'balanced');
    await page.locator('[data-ai-settings-panel]').waitFor({ state: 'visible' });
    assert.equal(await page.locator('[data-ai-mode=balanced]').getAttribute('aria-checked'), 'true');
    assert.equal(await page.locator('[data-mode-menu]').isHidden(), true);
    assert.equal((await page.locator('[data-mode-trigger]').innerText()).trim(), 'Balanced');
    assert.equal(paid, 0);
    await page.locator('[data-ai-save]').click();  // "Turn on and continue" (consent is pre-ticked)

    // Balanced: a small card led by the highlighted bottom line, expandable in place.
    // A loan question gets no pictures: they would only be decoration.
    await page.locator('#ai-search[data-stage=complete]').waitFor();
    assert.equal(paid, 1);
    assert.equal(await page.locator('.ai-visual').count(), 0);
    assert.equal(await page.locator('.ai-turn').last().locator('.ai-block').first().evaluate(n => n.classList.contains('ai-block--summary')), true);
    assert.ok(await page.locator('.ai-block--summary mark.ai-mark').count() === 1);
    assert.equal(await page.locator('#ai-search').evaluate(n => n.classList.contains('is-small')), true);
    await page.locator('[data-turn-more]').click();
    assert.equal(await page.locator('[data-turn-size]').getAttribute('aria-expanded'), 'true');
    assert.equal(await page.locator('[data-turn-followups] button').count(), 2);
    await page.locator('.ai-citation-chip').first().click();
    assert.equal(await page.locator('[data-ai-sources]').getAttribute('open'), '');

    // Go deeper replaces the quick answer with research in AI Mode; tool cards follow the lead paragraph.
    await page.locator('[data-turn-expand]').click();
    await page.locator('body.ai-fullview').waitFor();
    await page.locator('#ai-search[data-stage=complete]').waitFor();
    assert.equal(paid, 2);
    assert.equal(await page.locator('.ai-turn').count(), 1);
    assert.equal(await page.locator('.ai-tool-card').count(), 2);
    assert.equal(await page.locator('.ai-table-scroll table').count(), 1);
    const editor = page.locator('.ai-loan-edit').first();
    await editor.locator('[name=months]').fill('36');
    await editor.getByRole('button', { name: 'Recalculate' }).click();
    assert.ok((await page.locator('.ai-tool-card.is-edited').count()) === 1);
    assert.equal(paid, 2);
    await page.locator('#ai-search').screenshot({ path: path.resolve('screenshots/ai-research-desktop.png') });

    // Follow-up becomes a new turn and keeps the earlier one.
    await page.locator('#ai-question').fill('What changes with a shorter term?');
    await page.keyboard.press('Enter');
    await page.locator('#ai-search[data-stage=complete]').waitFor();
    assert.equal(paid, 3);
    assert.equal(await page.locator('.ai-turn').count(), 2);

    // Compare from the source rail.
    await page.locator('[data-ai-select]').click();
    await page.locator('.ai-source input').nth(0).check();
    await page.locator('.ai-source input').nth(1).check();
    await page.locator('[data-ai-compare]').click();
    await page.locator('#ai-search[data-stage=complete]').waitFor();
    assert.equal(paid, 4);
    assert.equal((await turn.locator('[data-turn-label]').textContent()).trim(), 'Comparison');

    // One way out and one depth: no view tabs, no Quick/Research switch. The trace has a dot per step,
    // and AI settings open from the bar.
    assert.equal(await page.locator('.ai-full-tab, .ai-depth, [data-ai-web], .ai-nav-rail').count(), 0);
    assert.ok(await turn.locator('.ai-trace i').count() > 0);
    await page.locator('[data-ai-bar-settings]').click();
    await page.locator('[data-ai-settings-panel]').waitFor({ state: 'visible' });
    assert.equal(await page.locator('[data-ai-bar-settings]').getAttribute('aria-expanded'), 'true');
    await page.keyboard.press('Escape');
    await page.locator('[data-ai-settings-panel]').waitFor({ state: 'hidden' });
    assert.equal(paid, 4);

    // Reload restores from the session without a new AI call.
    await page.reload();
    await page.locator('.ai-turn').first().waitFor();
    assert.equal(paid, 4);
    assert.ok((await turn.locator('[data-turn-meta]').innerText()).includes('no new AI call'));

    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.resolve('screenshots/ai-research-mobile.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.setViewportSize({ width: 1440, height: 1050 });

    // The switcher in AI Mode's bar is the one way back: Classic shows the links, keeps the conversation
    // one click away, and is remembered for the next searches.
    const remembered = page.waitForResponse(r => r.url().endsWith('/api/ai/preferences'));
    await chooseMode(page, 'classic');
    assert.equal((await remembered).request().postDataJSON().mode, 'classic');  // the reload below checks it was kept
    assert.equal(await page.locator('body').evaluate(n => n.classList.contains('ai-fullview')), false);
    assert.equal(await page.locator('[data-ai-workspace]').isVisible(), false);
    assert.ok((await page.locator('[data-ai-prompt-text]').innerText()).includes('still here'));
    assert.equal(await page.locator('.top .searchbar').getAttribute('data-mode'), 'classic');

    // Classic stays the default after a reload.
    await page.goto(url);
    assert.equal(await page.locator('[data-ai-mode=classic]').getAttribute('aria-checked'), 'true');
    // Stop leaves an honest, retryable state and the results stay usable. A question the server has
    // no saved answer for, so there is a live run to stop.
    await page.goto(url + '+for+a+car+' + Date.now());
    await page.locator('[data-ai-ask]').click();
    await page.locator('[data-turn-stop]').click();
    assert.equal(await page.locator('#ai-search').getAttribute('data-stage'), 'error');
    assert.ok(await page.locator('.result').count());

    // Utility answers never trigger automatic AI.
    const beforeUtility = paid;
    await page.goto('http://127.0.0.1:4749/search?q=15%25+of+2400');
    await page.waitForTimeout(300);
    assert.equal(paid, beforeUtility);

    // Settings app: edits save to the fixture's temporary .env and apply immediately.
    await page.goto('http://127.0.0.1:4749/settings#ai');
    await page.locator('[data-field=ai_daily_usd] [data-input]').fill('2');
    await page.keyboard.press('Control+s');
    await page.locator('[data-toast]').getByText('Saved and applied.').waitFor();
    assert.ok((await page.locator('[data-usage-usd]').first().innerText()).includes('$2.00'));
    await page.locator('[data-field=ai_daily_usd] [data-input]').fill('-1');
    await page.locator('[data-save]').click();
    await page.locator('[data-field=ai_daily_usd] [data-error]').waitFor();
    assert.deepEqual(errors, []);
    console.log('AI and Settings browser checks passed; screenshots saved in screenshots/.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
