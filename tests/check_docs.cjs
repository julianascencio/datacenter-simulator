// Exercise the generated documentation as a reader, including every source tutorial.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL, fileURLToPath } = require('node:url');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const root = path.resolve(process.argv[2] || 'docs/_build/html');
  const sourceRoot = path.resolve(__dirname, '../examples');
  const expectedExamples = fs.readdirSync(sourceRoot, { recursive: true })
    .filter(name => path.basename(name).startsWith('plot_') && name.endsWith('.py'))
    .map(name => name.replaceAll(path.sep, '/').replace(/\.py$/, '.html')).sort();
  assert.ok(expectedExamples.length > 0, 'Source tutorials must exist');
  const screenshots = path.resolve('outputs/docs-browser');
  fs.mkdirSync(screenshots, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(pathToFileURL(path.join(root, 'index.html')).href);
    const sections = ['User Guide', 'Example Gallery', 'API Reference', 'Research', 'Contributing'];
    for (const title of sections) {
      assert.ok(await page.getByRole('link', { name: title, exact: true }).count(), title);
    }
    assert.ok(await page.locator('img[alt="ASVA Consulting"]').evaluate(img => img.naturalWidth > 0));
    await page.screenshot({ path: path.join(screenshots, 'home-desktop.png'), fullPage: true });
    await page.locator('a[href="gallery/index.html"]').first().click();
    await page.waitForURL('**/gallery/index.html');
    const cards = page.locator('.sphx-glr-thumbcontainer');
    await cards.first().waitFor({ state: 'visible' });
    assert.equal(await cards.count(), expectedExamples.length, 'Every source tutorial must have a gallery card');
    await page.screenshot({ path: path.join(screenshots, 'gallery-desktop.png'), fullPage: true });
    const examples = await cards.locator('a.reference.internal').evaluateAll(links =>
      [...new Set(links.map(link => link.href.split('#')[0]))]);
    assert.deepEqual(examples.map(url => path.relative(path.join(root, 'gallery'),
      fileURLToPath(url)).split(path.sep).join('/')).sort(), expectedExamples,
      'Gallery links must match the complete source tutorial set');
    for (const url of examples) {
      await page.goto(url);
      const text = await page.locator('article').innerText();
      assert.match(text, /Level:.*(Beginner|Intermediate|Advanced)/);
      assert.match(text, /Step 1/);
      const figures = page.locator('img[src*="sphx_glr_"]:not([src*="thumb"])');
      assert.ok(await figures.count() >= 2, `Expected multiple plotted results: ${url}`);
      for (const image of await figures.all()) {
        assert.ok(await image.evaluate(img => img.complete && img.naturalWidth > 0));
      }
      const downloads = await page.locator('a.download').evaluateAll(links => links.map(a => a.href));
      for (const extension of ['.py', '.ipynb']) {
        const download = downloads.find(link => link.endsWith(extension));
        assert.ok(download, `Missing ${extension} download: ${url}`);
        assert.ok(fs.existsSync(fileURLToPath(download)));
      }
    }
    await page.setViewportSize({ width: 390, height: 844 });
    for (const [name, relative] of [
      ['home', 'index.html'], ['gallery', 'gallery/index.html'],
      ['tutorial', 'gallery/methods/plot_device_models.html'],
      ['engineering', 'user_guide/engineering.html'],
      ['gpu-lab', 'user_guide/gpu_lab.html'],
      ['gpu-tutorial', 'gallery/gpu_lab/plot_gpu_energy_lab.html'],
      ['grid-guide', 'user_guide/grid_management.html'],
      ['faraday-guide', 'user_guide/faraday.html'],
      ['faraday-example', 'gallery/analysis/plot_faraday_storage.html'],
      ['bridge-guide', 'user_guide/bridge_capacity.html'],
      ['bridge-example', 'gallery/analysis/plot_bridge_capacity.html'],
      ['continental-guide', 'user_guide/continental_capacity.html'],
      ['continental-example', 'gallery/analysis/plot_continental_capacity.html'],
      ['continental-atlas', '_static/lab/continental-capacity/atlas.html'],
      ['japan-siting-guide', 'user_guide/japan_power_siting.html'],
      ['japan-siting-example', 'gallery/analysis/plot_japan_power_siting.html'],
      ['grid-example', 'gallery/methods/plot_grid_management.html'],
      ['wyoming-example', 'gallery/analysis/plot_wyoming_recovery.html'],
      ['telemetry-guide', 'user_guide/telemetry.html'],
      ['telemetry-example', 'gallery/analysis/plot_unified_telemetry.html'],
      ['scada-guide', 'user_guide/scada.html'],
      ['scada-example', 'gallery/connectors/plot_scada_model.html'],
      ['infrastructure-guide', 'user_guide/infrastructure.html'],
      ['infrastructure-example', 'gallery/analysis/plot_infrastructure_content.html'],
      ['noise-guide', 'user_guide/acoustics.html'],
      ['noise-example', 'gallery/analysis/plot_noise_3d.html'],
      ['accuracy-example', 'gallery/analysis/plot_cfd_accuracy.html'],
      ['design-guide', 'user_guide/design.html'],
      ['design-example', 'gallery/methods/plot_facility_design.html'],
      ['power-quality-guide', 'user_guide/power_quality.html'],
      ['power-quality-example', 'gallery/analysis/plot_estatcom_power_quality.html'],
      ['power-guide', 'user_guide/power_architecture.html'],
      ['power-example', 'gallery/analysis/plot_800vdc_architecture.html'],
      ['cfd-guide', 'user_guide/cfd.html'],
      ['cfd-example', 'gallery/analysis/plot_cfd_heat_3d.html'],
    ]) {
      await page.goto(pathToFileURL(path.join(root, relative)).href);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false,
                   `Mobile page overflow: ${relative}`);
      await page.screenshot({ path: path.join(screenshots, `${name}-mobile.png`), fullPage: true });
    }
    await page.goto(pathToFileURL(path.join(root, 'user_guide/dc_single_line.html')).href);
    const diagram = page.locator('img[alt="Model-derived DC source, main busbar, rack converters and loads"]');
    assert.ok(await diagram.evaluate(img => img.complete && img.naturalWidth > 0));
    assert.ok(await page.locator('a.download[href$=".svg"]').count());
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.screenshot({ path: path.join(screenshots, 'single-line-guide-mobile.png'), fullPage: true });
    await page.goto(pathToFileURL(path.join(root, '_static/lab/continental-capacity/atlas.html')).href);
    assert.match(await page.locator('#stats').innerText(), /47.63 GW/);
    await page.getByRole('button', { name: 'Reference', exact: true }).click();
    await page.getByRole('button', { name: 'Inference gaps' }).click();
    assert.match(await page.locator('#detail').innerText(), /Athens/);
    for (const region of ['Europe', 'North America', 'South America', 'Africa', 'Oceania', 'Asia', 'World']) {
      await page.selectOption('#region', region);
      assert.equal(await page.locator('.pin').count(), await page.locator('#list tbody tr').count());
      assert.ok(await page.locator('.pin').count() > 0);
    }
    await page.selectOption('#region', 'Europe');
    await page.getByRole('button', { name: 'Local', exact: true }).click();
    await page.getByRole('button', { name: 'Candidate hubs' }).click();
    assert.match(await page.locator('#detail').innerText(), /Athens/);
    assert.deepEqual(errors, []);
    console.log('Documentation navigation, all source tutorials, figures, downloads and mobile layout passed.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
