const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, acceptDownloads: true });
    const errors = [], requests = [];
    page.on('pageerror', err => errors.push(String(err)));
    const html = await fs.readFile('static/analytics.html', 'utf8');
    const today = await page.evaluate(() => { const d = new Date(); return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-'); });
    const direct = 'https://www.amazon.com/dp/B00EXAMPLE?tag=fixture-20';
    const metrics = {
      subjects: [{ id: 1, label: 'Recorded video', reference: 'fixture', platform: 'YouTube', scope: 'Post' }],
      reports: [{ subject: 1, label: 'Recorded video', creative: '', platform: 'YouTube', scope: 'Post', source: 'Fixture', start: today, end: today, recorded: today, counts: { views: 0 }, kind: 'Daily', ctr: null, roas: null, test: 'Fixture' }]
    };
    const products = { products: [
      { name: 'Direct fixture', store: direct, clicks: 4, week: 0, views: null, sales: 0, posts: [], channels: [{ channel: 'YouTube', clicks: 4, link: direct }], clicks_note: "New clicks are counted in Amazon's own report" },
      { name: 'Tracked fixture', store: 'https://example.org/product', clicks: 0, week: 0, views: 0, sales: 2, posts: [], channels: [{ channel: 'Facebook', clicks: 0, link: 'https://example.org/redirect' }] }
    ], orders_state: 'connected' };
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      assert.equal(url.origin, 'https://fixture.invalid');
      const method = route.request().method();
      const path = url.pathname;
      requests.push([path, method].join(' '));
      if (path === '/analytics' && method === 'GET') return route.fulfill({ body: html, contentType: 'text/html' });
      if (path === '/api/v1/ad-results' && method === 'GET') return route.fulfill({ json: metrics });
      if (path === '/api/v1/product-results' && method === 'GET') return route.fulfill({ json: products });
      if (path === '/api/v1/owner-device/enter' && method === 'POST') return route.fulfill({ json: {} });
      return route.abort();
    });
    await page.goto('https://fixture.invalid/analytics?report=1');
    const download = page.getByRole('button', { name: 'Download CSV' });
    await download.waitFor({state:'visible'});
    await page.waitForFunction(() => !document.getElementById('downloadReport').disabled);
    for (const [title, message] of [
      ['Direct fixture / YouTube', 'Historical TrafficLift redirects only'],
      ['Tracked fixture / Facebook', 'Store clicks: 0'],
      ['Recorded video [ID 1]', 'Views: 0']
    ]) {
      const summary = page.locator('#reportPreview summary').filter({ hasText: title });
      await summary.click();
      const body = await summary.locator('..').innerText();
      assert.ok(body.includes(message), body);
    }
    assert.ok((await page.locator('#reportPreview').innerText()).includes('Attributed orders: Unavailable'));
    assert.ok(await page.locator('#reportBox').evaluate(box => box.scrollWidth <= box.clientWidth), 'Report is wider than the viewport');
    const [file] = await Promise.all([page.waitForEvent('download'), download.click()]);
    const csv = await fs.readFile(await file.path(), 'utf8');
    assert.match(csv, /"Direct fixture \/ YouTube".*"Store clicks","4","Historical TrafficLift redirects only/);
    assert.match(csv, /"Tracked fixture \/ Facebook".*"Store clicks","0","All recorded clicks/);
    assert.match(csv, /"Views","0","Daily; source-reported/);
    assert.match(csv, /"Attributed orders","","Not supplied/);
    const before = requests.length;
    await page.getByRole('button', { name: 'Generate Analytics Report' }).click();
    await page.waitForFunction(() => !document.getElementById('downloadReport').disabled);
    assert.deepEqual(requests.slice(before).sort(), ['/api/v1/ad-results GET', '/api/v1/product-results GET']);
    assert.deepEqual(errors, []);
    console.log('PASS: phone-width report, CSV, metric coverage, and read-only regeneration.');
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
