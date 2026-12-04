// Exercise the exported file, actual controls, downloads, mobile layout and untrusted labels.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const report = path.resolve(process.argv[2] || 'outputs/site_selection/demo/site-selection.html');
  const artifacts = path.resolve('outputs/site-selection-browser');
  fs.mkdirSync(artifacts, { recursive: true });
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [], remote = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') errors.push(message.text());
    });
    page.on('request', request => {
      if (/^https?:/.test(request.url())) remote.push(request.url());
    });
    await page.goto(pathToFileURL(report).href);
    await page.waitForFunction(() => window.SITING_READY === true);
    assert.equal(new URL(page.url()).protocol, 'file:');
    const data = JSON.parse(await page.locator('#siting-data').textContent());
    const candidates = data.study.candidates;
    assert.ok(candidates.length > 1, 'Browser fixture needs multiple candidate parcels');
    const rows = page.locator('#candidate-table tbody tr');
    assert.equal(await rows.count(), candidates.length);
    await page.waitForFunction(() => document.getElementById('map')._fullLayout);

    const second = candidates[1];
    await rows.nth(1).click();
    assert.match(await page.locator('#parcel-detail').innerText(), new RegExp(second.parcel_id));
    assert.equal(await rows.nth(1).getAttribute('class'), 'selected');
    await rows.first().focus();
    await page.keyboard.press('Enter');
    assert.equal(await rows.first().getAttribute('class'), 'selected');
    await page.locator('#search').fill('NO_MATCH_FOR_SITING_BROWSER_TEST');
    assert.equal(await rows.count(), 0);
    await page.locator('#search').fill(second.parcel_id);
    assert.ok((await rows.count()) >= 1);
    assert.ok((await rows.allTextContents()).every(text => text.includes(second.parcel_id)));
    await page.locator('#search').fill('');
    for (const status of ['needs_evidence', 'passes_screen', 'rejected']) {
      await page.locator('#status-filter').selectOption(status);
      assert.equal(await rows.count(), candidates.filter(item => item.status === status).length);
    }
    await page.locator('#status-filter').selectOption('all');

    await page.locator('[data-layer="grid"]').uncheck();
    await page.waitForFunction(() => !document.getElementById('map').data.some(t => t.name === 'Grid nodes'));
    await page.locator('[data-layer="grid"]').check();
    await page.waitForFunction(() => document.getElementById('map').data.some(t => t.name === 'Grid nodes'));
    await page.locator('#map-scope').selectOption('national');
    await page.waitForFunction(() => document.getElementById('map').layout.xaxis.range[0] < -19);
    await page.locator('#map-scope').selectOption('pilot');

    const downloadPromise = page.waitForEvent('download');
    await page.locator('#download-results').click();
    const download = await downloadPromise;
    assert.equal(download.suggestedFilename(), 'site-selection-results.json');
    const resultPath = path.join(artifacts, download.suggestedFilename());
    await download.saveAs(resultPath);
    const downloaded = JSON.parse(fs.readFileSync(resultPath, 'utf8'));
    assert.equal(downloaded.candidates.length, candidates.length);
    assert.equal(downloaded.grid.length, data.study.grid.length);
    assert.equal(downloaded.sources.length, data.study.sources.length);

    await page.locator('#it_load_mw').fill('30');
    const scenarioPromise = page.waitForEvent('download');
    await page.locator('#apply-scenario').click();
    const scenario = await scenarioPromise;
    const scenarioPath = path.join(artifacts, scenario.suggestedFilename());
    await scenario.saveAs(scenarioPath);
    assert.equal(JSON.parse(fs.readFileSync(scenarioPath, 'utf8')).it_load_mw, 30);
    assert.equal(await rows.count(), candidates.length, 'Offline export must not pretend to recalculate');

    await page.screenshot({ path: path.join(artifacts, 'desktop.png'), fullPage: true });
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
      for (const panel of ['climate', 'inventory', 'sources', 'map']) {
        console.log(`Checking site-selection ${panel} at ${width}px`);
        await page.locator(`[data-panel="${panel}"]`).click();
        assert.equal(await page.locator(`#panel-${panel}`).isVisible(), true);
        assert.equal(await page.locator(`[data-panel="${panel}"]`).getAttribute('aria-selected'), 'true');
        if (panel === 'climate') {
          await page.waitForFunction(() => document.getElementById('weather-chart')._fullLayout);
          assert.equal(await page.locator('#climate-table tbody tr').count(), data.study.climate.length);
          if (Object.keys(data.weather).length) {
            assert.ok(await page.locator('#weather-chart').evaluate(el => el.data.length > 0));
          }
        } else if (panel === 'inventory') {
          await page.waitForFunction(() => document.getElementById('inventory-chart')._fullLayout);
          assert.equal(await page.locator('#inventory-table tbody tr').count(), Math.min(1000, data.projects.length));
          if (data.projects.length) {
            const category = data.projects[0].category;
            await page.locator('#inventory-category').selectOption(category);
            assert.equal(await page.locator('#inventory-table tbody tr').count(),
              Math.min(1000, data.projects.filter(item => item.category === category).length));
            await page.locator('#inventory-category').selectOption('all');
          }
        } else if (panel === 'sources') {
          assert.equal(await page.locator('#source-list .source').count(), data.study.sources.length);
          assert.match(await page.locator('#panel-sources').innerText(), /Retrieval time, observation date/);
        }
        try {
          await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth + 1);
        } catch (error) {
          const overflow = await page.evaluate(() => ({
            viewport: innerWidth,
            document: document.documentElement.scrollWidth,
            elements: [...document.body.querySelectorAll('*')].map(element => {
              const rect = element.getBoundingClientRect();
              return { tag: element.tagName, id: element.id,
                class: element.getAttribute('class'), left: rect.left,
                right: rect.right, width: rect.width };
            }).filter(rect => rect.width && (rect.right > innerWidth + 1 || rect.left < -1))
              .slice(0, 25),
          }));
          await page.screenshot({ path: path.join(artifacts, `overflow-${panel}-${width}.png`),
            fullPage: true });
          throw new Error(`Horizontal overflow in ${panel} at ${width}px: ${JSON.stringify(overflow)}`,
            { cause: error });
        }
      }
      if (width === 390) await page.screenshot({ path: path.join(artifacts, 'mobile.png'), fullPage: true });
    }
    // Synthetic reports require no external requests; real reports may carry explicit satellite assets.
    if (!data.imagery.features?.length) assert.deepEqual(remote, []);

    // Exercise DOM/URL insertion using hostile upstream labels, keeping the JSON script encoded safely.
    const malicious = '</script><img id="siting-xss" src="x" onerror="window.__SITING_XSS=1">';
    data.study.candidates[0].name = malicious;
    data.study.sources.push({ source_id: 'xss-test', title: malicious,
      url: 'javascript:window.__SITING_XSS=2', notes: malicious, status: 'synthetic' });
    data.projects.push({ name: malicious, category: 'test', status: malicious });
    const encoded = JSON.stringify(data).replaceAll('<', '\\u003c');
    const injected = fs.readFileSync(report, 'utf8').replace(
      /(<script id="siting-data" type="application\/json">)[\s\S]*?(<\/script>)/,
      (_, opening, closing) => opening + encoded + closing,
    );
    const xssPath = path.join(artifacts, 'untrusted-labels.html');
    fs.writeFileSync(xssPath, injected);
    await page.goto(pathToFileURL(xssPath).href);
    await page.waitForFunction(() => window.SITING_READY === true);
    assert.ok((await page.locator('#candidate-table').innerText()).includes(malicious));
    await page.locator('[data-panel="sources"]').click();
    assert.ok((await page.locator('#source-list').innerText()).includes(malicious));
    assert.equal(await page.locator('#siting-xss').count(), 0);
    assert.equal(await page.locator('a[href^="javascript:"]').count(), 0);
    assert.equal(await page.evaluate(() => window.__SITING_XSS), undefined);
    assert.deepEqual(errors, []);
    console.log('Site-selection offline controls, maps, charts, downloads, mobile and XSS checks passed.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
