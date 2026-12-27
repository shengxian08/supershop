'use strict';
// Validate only the offline learning document; never start the project or call its API.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
const { createRequire } = require('node:module');
const projectRequire = createRequire(path.resolve(__dirname, '../../frontend/package.json'));
const { chromium } = projectRequire('@playwright/test');
(async () => {
  const browser = await chromium.launch({ headless: true });
  const errors = [];
  const networkRequests = [];
  const checks = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route(/^https?:/, route => {
      networkRequests.push(route.request().url());
      return route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto(pathToFileURL(path.join(__dirname, 'supershop-learning-map.html')).href);
    await page.locator('.node').first().waitFor();
    assert.equal(await page.locator('.node').count(), 9);
    checks.push('Local file opens in Chromium and draws overview');
    await page.screenshot({ path: path.join(__dirname, 'preview-desktop.png'), fullPage: true });
    await page.locator('#branch-nav button[data-id="commerce"]').click();
    await page.locator('.node[data-id="buy-now"]').click();
    assert.match(await page.locator('#detail').innerText(), /200000/);
    await page.locator('#mark-learned').click();
    assert.match(await page.locator('#progress-text').innerText(), /已学会 1 \/ 63/);
    await page.reload();
    assert.match(await page.locator('#progress-text').innerText(), /已学会 1 \/ 63/);
    checks.push('Topic details, learning mark and persistence survive reload');
    await page.locator('#search').fill('useWorkspace');
    assert.ok(await page.locator('#search-results button').count() > 0);
    await page.locator('#search-results button').first().click();
    assert.match(await page.locator('#detail').innerText(), /useWorkspace/);
    checks.push('Search reveals source-backed nodes');
    await page.locator('#overview').click();
    await page.locator('#expand').click();
    assert.equal(await page.locator('.node').count(), 64);
    const transform = await page.locator('#viewport').getAttribute('transform');
    assert.ok(!/NaN|Infinity/.test(transform));
    await page.locator('#collapse').click();
    assert.equal(await page.locator('.node').count(), 9);
    checks.push('All 64 nodes expand and collapse with finite layout');
    await page.locator('#branch-nav button[data-id="agent"]').click();
    await page.locator('.node[data-id="loop"]').click();
    await page.screenshot({ path: path.join(__dirname, 'preview-agent.png'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#overview').click();
    const mobileWidth = await page.evaluate(() => ({ viewport: innerWidth, body: document.documentElement.scrollWidth }));
    assert.ok(mobileWidth.body <= mobileWidth.viewport, JSON.stringify(mobileWidth));
    await page.screenshot({ path: path.join(__dirname, 'preview-mobile.png'), fullPage: true });
    checks.push('390px mobile layout has no horizontal page overflow');
    assert.deepEqual(errors, []);
    assert.deepEqual(networkRequests, []);
    checks.push('No JavaScript errors or HTTP requests');
    const reportPath = path.join(__dirname, 'validation.json');
    const report = JSON.parse(fs.readFileSync(reportPath, 'utf8'));
    report.browser_validation = {
      checked_at: new Date().toISOString(),
      engine: await browser.version(),
      passed: checks.length,
      checks,
      errors,
      network_requests: networkRequests,
    };
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2), 'utf8');
    console.log(JSON.stringify(report.browser_validation, null, 2));
    await context.close();
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
