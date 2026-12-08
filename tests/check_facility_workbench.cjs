// Exercise the installed Python product inside the same iframe policy as the office.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function check() {
  const tmp = await fs.mkdtemp(path.join(os.tmpdir(), "dc-workbench-browser-"));
  const office = http.createServer();
  let python, browser;
  try {
    office.listen(0, "127.0.0.1");
    await once(office, "listening");
    const origin = "http://127.0.0.1:" + office.address().port;
    const childCode = [
      "import sys", "from pathlib import Path",
      "from datacenter_simulator.workbench.server import Studio",
      "with Studio(Path(sys.argv[1]), sys.argv[2]) as app:",
      "    print(app.launch_url, flush=True)", "    app.serve_forever()",
    ].join("\n");
    python = spawn("python", ["-u", "-c", childCode, path.join(tmp, "studies.db"), origin],
      { stdio: ["ignore", "pipe", "inherit"] });
    const lines = createInterface({ input: python.stdout });
    const launch = await Promise.race([
      once(lines, "line").then(([line]) => new URL(line)),
      once(python, "exit").then(() => { throw Error("Product exited before startup"); }),
    ]);
    office.on("request", (_req, res) => {
      res.setHeader("Content-Type", "text/html");
      res.setHeader("Content-Security-Policy", "frame-src " + launch.origin);
      res.end('<meta name="viewport" content="width=device-width,initial-scale=1"><title>Office</title>' +
        '<iframe title="Data Center Simulator" style="border:0;width:100%;height:90vh" ' +
        'sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-downloads" ' +
        'referrerpolicy="no-referrer" src="' + launch.href + '"></iframe>');
    });
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
    await page.goto(origin);
    const frame = page.frameLocator("iframe");
    await frame.getByText("Simulation complete", { exact: false }).waitFor();
    assert.equal(await frame.locator("#hourly tr").count(), 24);
    await frame.getByRole("button", { name: "Save study" }).click();
    await frame.getByText("Study saved on this workstation.").waitFor();
    await frame.locator("#preset").selectOption("constrained");
    await frame.getByRole("heading", { name: "Grid-constrained campus" }).waitFor();
    await frame.locator("#baseline").selectOption({ index: 1 });
    await frame.locator("#comparison").getByText("Unserved energy").waitFor();
    const download = page.waitForEvent("download");
    await frame.getByRole("button", { name: "Export CSV" }).click();
    const csv = await download;
    assert.match(csv.suggestedFilename(), /-hourly\.csv$/);
    const text = await fs.readFile(await csv.path(), "utf8");
    assert.equal(text.trim().split(/\r?\n/).length, 25);
    await page.setViewportSize({ width: 390, height: 844 });
    await frame.locator("#racks").fill("84");
    assert(await frame.getByRole("button", { name: "Save study" }).isDisabled());
    await frame.getByRole("button", { name: "Run simulation" }).click();
    await frame.getByText("Simulation complete", { exact: false }).waitFor();
    assert(await frame.locator("body").evaluate(b => b.scrollWidth <= b.clientWidth + 1));
    await frame.getByRole("button", { name: "Saved studies" }).click();
    await frame.getByRole("button", { name: /AI inference hall/ }).click();
    await frame.getByRole("heading", { name: "AI inference hall" }).waitFor();
    console.log("Embedded facility browser checks passed on desktop and mobile.");
  } finally {
    if (browser) await browser.close();
    if (python && python.exitCode === null) {
      const done = once(python, "exit");
      python.kill();
      await done;
    }
    office.close();
    await fs.rm(tmp, { recursive: true, force: true });
  }
}
check().catch(error => { console.error(error); process.exitCode = 1; });
