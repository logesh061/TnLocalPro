// Runs extension/maps-parser.js on a saved real sample inside local headless Chrome.
// The sample is untrusted: its scripts are removed, CSP allows only our nonce, DNS is disabled.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');

const ROOT = path.join(__dirname, '../..');
const CHROME = ['/usr/bin/google-chrome', '/usr/bin/chromium-browser'].find(file => fs.existsSync(file));
const sample = stem => [`${stem}.html`, `${stem}.html.html`]
  .map(name => path.join(ROOT, 'samples', name)).find(file => fs.existsSync(file));

function run(file, expression) {
  const nonce = crypto.randomBytes(16).toString('base64');
  const page = fs.readFileSync(file, 'utf8')
    .replace(/<script\b[\s\S]*?<\/script\s*>/gi, '')
    .replace(/<meta\b[^>]*http-equiv[^>]*>/gi, '')
    .replace(/<head[^>]*>/i, head => `${head}<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'"><meta charset="utf-8">`);
  const parser = fs.readFileSync(path.join(ROOT, 'extension/maps-parser.js'), 'utf8');
  const runner = `<script nonce="${nonce}">${parser}</script><script nonce="${nonce}">
    const out = document.createElement('pre'); out.id = 'tnscrap-out';
    out.textContent = btoa(unescape(encodeURIComponent(JSON.stringify(${expression}))));
    document.body.append(out);</script>`;
  const work = fs.mkdtempSync(path.join(ROOT, 'samples', '.tmp-'));
  try {
    const input = path.join(work, 'page.html');
    fs.writeFileSync(input, page + runner, { mode: 0o600 });
    const dom = execFileSync(CHROME, ['--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking',
      '--host-resolver-rules=MAP * ~NOTFOUND', `--user-data-dir=${path.join(work, 'profile')}`, '--dump-dom', `file://${input}`],
    { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, timeout: 60000, stdio: ['ignore', 'pipe', 'ignore'] });
    const encoded = dom.match(/<pre id="tnscrap-out">([^<]*)<\/pre>/)?.[1];
    if (!encoded) throw new Error('Parser produced no output');
    return JSON.parse(Buffer.from(encoded, 'base64').toString('utf8'));
  } finally {
    fs.rmSync(work, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}

// The business page's address-bar URL was not supplied, so the same business's link in
// that page's own results list stands in for it.
// samples/urls.txt (optional, local): the business page's address-bar URL.
function businessUrl() {
  const file = path.join(ROOT, 'samples', 'urls.txt');
  if (!fs.existsSync(file)) return null;
  return fs.readFileSync(file, 'utf8').split(/\s+/).find(value => value.includes('/maps/place/')) ?? null;
}

function extract() {
  const results = sample('coimbatore-results'), business = sample('coimbatore-business');
  return {
    results: run(results, 'TnMaps.scan(document)'),
    live: businessUrl() && run(business, `(() => {
      const url = ${JSON.stringify(businessUrl()).replace(/</g, '\\u003c')};
      const result = { url, placeId: TnMaps.placeId(url), featureId: TnMaps.featureId(url),
        coordinates: TnMaps.coordinates(url), profile: TnMaps.profile(document, url) };
      document.querySelector('div[role="feed"]').remove(); // As when a listing is opened directly.
      return { ...result, withoutList: TnMaps.profile(document, url) };
    })()`),
    ...run(business, `(() => {
      const list = TnMaps.scan(document);
      const title = document.querySelector('h1.DUwDvf').textContent.replace(/\\s+/g, ' ').trim();
      const url = list.find(item => item.business_name === title).maps_url;
      const other = list.find(item => item.business_name !== title).maps_url;
      const base = 'https://www.google.com/maps/place/Aadhis+Painting+Contractors/';
      const feature = url.match(/!1s(0x[0-9a-f]+:0x[0-9a-f]+)/)[1];
      return { businessList: list, profile: TnMaps.profile(document, url),
               featureOnly: TnMaps.profile(document, base + 'data=!1s' + feature),
               bare: TnMaps.profile(document, base + '@11.02,76.96,17z'), stale: TnMaps.profile(document, other),
               searchPage: TnMaps.profile(document, 'https://www.google.com/maps/search/x') };
    })()`),
  };
}

const available = !!(CHROME && sample('coimbatore-results') && sample('coimbatore-business'));
module.exports = { extract, available };
if (require.main === module) process.stdout.write(JSON.stringify(extract()));
