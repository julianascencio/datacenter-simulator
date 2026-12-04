// Exercise the offline decision report and audit downloads at desktop/mobile sizes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL, fileURLToPath } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const report = path.resolve(process.argv[2] || 'outputs/bridge-capacity/bridge-capacity.html');
  const screenshots = path.resolve('outputs/bridge-capacity-browser');
  assert.ok(fs.existsSync(report), `Generate the report before checking it: ${report}`);
  fs.mkdirSync(screenshots, { recursive: true });
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
      || process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 1000 },
      offline: true,
    });
    const page = await context.newPage();
    const errors = [], remote = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') errors.push(message.text());
    });
    page.on('request', request => {
      if (/^https?:/.test(request.url())) remote.push(request.url());
    });
    await page.goto(pathToFileURL(report).href);
    await page.waitForFunction(() => {
      const charts = [...document.querySelectorAll('.js-plotly-plot')];
      return charts.length === 5 && charts.every(chart =>
        chart.data?.length && chart._fullLayout && chart.querySelector('.main-svg'));
    });
    const text = await page.locator('body').innerText();
    assert.match(text, /Synthetic decision case/);
    assert.match(text, /Every numerical input is illustrative/);
    assert.match(text, /facility import limits/);
    assert.match(text, /Incremental NPV/);
    assert.match(text, /Wait for campus/);
    assert.match(text, /One 25 MW facility/);
    assert.match(text, /Three facilities: 20 \+ 25 \+ 30 MW/);
    assert.match(text, /negative incremental NPV remains visible/);
    assert.equal(await page.locator('table').first().locator('tbody tr').count(), 3);

    // Test an actual Plotly control, not just the presence of placeholder divs.
    const firstChart = page.locator('.js-plotly-plot').first();
    await firstChart.locator('.legendtoggle').first().click();
    await page.waitForFunction(() =>
      document.querySelector('.js-plotly-plot').data[0].visible === 'legendonly');
    await firstChart.locator('.legendtoggle').first().click();
    await page.waitForFunction(() =>
      document.querySelector('.js-plotly-plot').data[0].visible === true);

    const downloads = await page.locator('.downloads a')
      .evaluateAll(links => links.map(link => link.href));
    const expected = [
      'inputs.json', 'comparison.csv', 'monthly.csv', 'sites.csv',
      'sensitivity.csv', 'delay_thresholds.csv', 'sources.json', 'manifest.json',
    ];
    assert.deepEqual(downloads.map(href => path.basename(fileURLToPath(href))).sort(),
      expected.sort());
    for (const href of downloads) {
      const download = fileURLToPath(href);
      assert.equal(path.dirname(download), path.dirname(report));
      assert.ok(fs.statSync(download).isFile(), `Missing audit download: ${download}`);
      assert.ok(fs.statSync(download).size > 0, `Empty audit download: ${download}`);
    }

    for (const [name, viewport] of [
      ['desktop', { width: 1440, height: 1000 }],
      ['mobile', { width: 390, height: 844 }],
    ]) {
      await page.setViewportSize(viewport);
      await page.waitForFunction(() =>
        document.documentElement.scrollWidth <= innerWidth
        && document.body.scrollWidth <= innerWidth);
      await page.screenshot({ path: path.join(screenshots, `${name}.png`), fullPage: true });
    }
    assert.deepEqual(errors, [], 'The report must load without browser errors');
    assert.deepEqual(remote, [], 'The report must run without network requests');
    console.log('Bridge-capacity charts, interaction, audit downloads and offline desktop/mobile checks passed.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
