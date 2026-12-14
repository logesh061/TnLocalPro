// Real Chromium + real extension + real Flask (temporary database). Google Maps is NOT
// contacted: the saved real samples are served in its place and the network is blocked.
// Run: node --experimental-websocket tests/e2e/run.js
// Uses its own port (8766) and a copy of the extension pointed at it, so a running
// TnScrap server and its database are not touched.
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const assert = require('node:assert');
const { spawn, execFileSync } = require('node:child_process');

const ROOT = path.join(__dirname, '../..');
const WORK = path.join(ROOT, 'data', 'e2e-tmp'); // Snap Chromium cannot use hidden or /tmp paths.
const CHROMIUM = '/snap/bin/chromium';
const PORT = Number(process.env.TNSCRAP_E2E_PORT || 8766);
const DASHBOARD = `http://127.0.0.1:${PORT}`;
const EXTENSION = path.join(WORK, 'extension');
const env = { ...process.env, TNSCRAP_DB_PATH: path.join(WORK, 'e2e.db'), TNSCRAP_PORT: String(process.env.TNSCRAP_E2E_PORT || 8766), PYTHONDONTWRITEBYTECODE: '1' };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(check, what, ms = 20000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(250)) {
    const value = await check().catch(() => null);
    if (value) return value;
  }
  throw new Error('Timed out waiting for ' + what);
}

const clean = file => fs.readFileSync(path.join(ROOT, 'samples', file), 'utf8')
  .replace(/<script\b[\s\S]*?<\/script\s*>/gi, '').replace(/<meta\b[^>]*http-equiv[^>]*>/gi, '');
const RESULTS = clean('coimbatore-results.html');
const BUSINESS = clean(fs.existsSync(path.join(ROOT, 'samples/coimbatore-business.html')) ? 'coimbatore-business.html' : 'coimbatore-business.html.html');
const LIVE_URL = fs.readFileSync(path.join(ROOT, 'samples/urls.txt'), 'utf8').split(/\s+/).find(v => v.includes('/maps/place/'));

let server, browser;
async function startServer() {
  server = spawn('python3', ['-m', 'backend.app'], { cwd: ROOT, env, stdio: 'ignore' });
  await until(async () => (await fetch(`${DASHBOARD}/api/v1/health`)).ok, 'Flask');
}
async function stopServer() {
  if (!server) return;
  const closed = new Promise(resolve => server.once('exit', resolve));
  server.kill(); server = null;
  await closed;
}

async function startBrowser(withExtension = true) {
  const profile = path.join(WORK, withExtension ? 'profile' : 'plain-profile');
  fs.rmSync(path.join(profile, 'DevToolsActivePort'), { force: true });
  const child = spawn(CHROMIUM, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run',
    ...(withExtension ? [`--load-extension=${EXTENSION}`] : []), '--disable-background-networking',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', 'about:blank'], { stdio: 'ignore' });
  const [port, endpoint] = await until(async () => {
    const lines = fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n');
    return lines[1] && lines;
  }, 'Chromium', 40000);
  const socket = new WebSocket(`ws://127.0.0.1:${port}${endpoint}`);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let next = 0;
  const waiting = new Map(), pages = new Map();
  const cdp = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    waiting.set(++next, { resolve, reject });
    socket.send(JSON.stringify({ id: next, method, params, sessionId }));
  });
  socket.onmessage = async ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) {
      const call = waiting.get(message.id);
      return message.error ? call.reject(new Error(message.error.message)) : call.resolve(message.result);
    }
    const { method, params, sessionId } = message;
    if (method === 'Target.attachedToTarget') {
      const id = params.sessionId;
      if (params.targetInfo.type === 'page') {
        pages.set(params.targetInfo.targetId, id);
        await cdp('Fetch.enable', { patterns: [{ urlPattern: 'https://www.google.com/*' }] }, id).catch(() => {});
      }
      await cdp('Runtime.runIfWaitingForDebugger', {}, id).catch(() => {});
    }
    if (method === 'Fetch.requestPaused') {
      const maps = new URL(params.request.url).pathname.startsWith('/maps/');
      await cdp('Fetch.fulfillRequest', { requestId: params.requestId, responseCode: maps ? 200 : 404,
        responseHeaders: [{ name: 'Content-Type', value: 'text/html; charset=utf-8' }],
        body: Buffer.from(maps ? RESULTS : '').toString('base64') }, sessionId).catch(() => {});
    }
  };
  await cdp('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  const targets = async () => (await cdp('Target.getTargets')).targetInfos;
  const evaluate = async (targetId, expression) => {
    const session = await until(async () => pages.get(targetId), 'page session');
    const { result, exceptionDetails } = await cdp('Runtime.evaluate',
      { expression, awaitPromise: true, returnByValue: true }, session);
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description);
    return result.value;
  };
  browser = {
    cdp, targets, evaluate,
    async popup(extensionId) {
      const { targetId } = await cdp('Target.createTarget', { url: `chrome-extension://${extensionId}/popup.html` });
      await until(() => evaluate(targetId, `!!document.getElementById('district')`), 'popup');
      return targetId;
    },
    async close() {
      const exited = new Promise(resolve => child.once('exit', resolve));
      await cdp('Browser.close').catch(() => child.kill());
      await Promise.race([exited, sleep(10000)]);
      socket.close();
    },
  };
  return browser;
}

const query = sql => JSON.parse(execFileSync('python3', ['-I', '-c',
  'import sqlite3,json,sys;print(json.dumps(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchall()))',
  env.TNSCRAP_DB_PATH, sql], { encoding: 'utf8' }));

const results = [];
async function step(name, run) {
  await run();
  results.push(name);
  console.log('PASS', name);
}

async function main() {
  await new Promise((resolve, reject) => {
    const probe = net.createServer().once('error', () => reject(new Error('The end-to-end port is in use. Set TNSCRAP_E2E_PORT to a free one.')))
      .listen(PORT, '127.0.0.1', () => probe.close(resolve));
  });
  fs.rmSync(WORK, { recursive: true, force: true });
  fs.mkdirSync(WORK, { recursive: true });
  fs.cpSync(path.join(ROOT, 'extension'), EXTENSION, { recursive: true });
  for (const name of ['api.js', 'manifest.json', 'background.js', 'dashboard-bridge.js']) {
    const file = path.join(EXTENSION, name);
    fs.writeFileSync(file, fs.readFileSync(file, 'utf8').replaceAll('8765', String(PORT)));
  }
  execFileSync('python3', ['-m', 'backend.seed'], { cwd: ROOT, env, stdio: 'ignore' });
  await startServer();
  await startBrowser();
  let extensionId, popup, maps;
  const text = id => browser.evaluate(popup, `document.getElementById('${id}').textContent`);
  const click = id => browser.evaluate(popup, `document.getElementById('${id}').click()`);
  const counts = pattern => until(async () => pattern.test(await text('counts')), `counts ${pattern}`);
  const choose = (id, label) => until(() => browser.evaluate(popup, `(() => {
    const select = document.getElementById('${id}');
    const option = [...select.options].find(o => o.text === ${JSON.stringify(label)});
    if (!option) return false;
    select.value = option.value; select.dispatchEvent(new Event('change')); return true; })()`), `${id}=${label}`);
  const mapsTab = () => until(async () => (await browser.targets()).find(t => t.url.startsWith('https://www.google.com/maps/')), 'Maps tab');

  await step('extension loads in Chromium', async () => {
    const worker = await until(async () => (await browser.targets()).find(t => t.url.endsWith('/background.js')), 'service worker');
    extensionId = new URL(worker.url).host;
    popup = await browser.popup(extensionId);
  });
  await step('capture session is created from the popup and the Maps tab opens', async () => {
    await choose('district', 'Coimbatore'); await choose('location', 'Gandhipuram');
    await choose('service', 'Painting Services'); await choose('phrase', 'Painting Contractors');
    await until(() => browser.evaluate(popup, `!document.getElementById('start').disabled`), 'start enabled');
    await click('start');
    maps = (await mapsTab()).targetId;
    assert.deepStrictEqual(query('select status from capture_sessions'), [['capturing']]);
  });
  await step('10 result cards (1 sponsored) are saved to the draft, not yet to the server', async () => {
    await counts(/^10 observed · 10 with phone · 1 sponsored · 0 saved on server · 10 to submit/);
    assert.deepStrictEqual(query('select count(*) from businesses'), [[0]]);
  });
  await step('business panel merges into its card without creating an 11th record', async () => {
    const body = BUSINESS.slice(BUSINESS.search(/<body/i));
    await browser.evaluate(maps, `history.pushState({}, '', ${JSON.stringify(new URL(LIVE_URL).pathname)});
      document.body.innerHTML = new DOMParser().parseFromString(${JSON.stringify(body)}, 'text/html').body.innerHTML;`);
    await sleep(3500);
    await counts(/^10 observed/);
    const exported = await browser.evaluate(popup, `chrome.runtime.sendMessage({type:'STATE'}).then(s =>
      chrome.runtime.sendMessage({type:'EXPORT', id:s.result.drafts[0].id}))`);
    const aadhis = exported.result.records.find(r => r.business_name === 'Aadhis Painting Contractors');
    assert.match(aadhis.address, /641012$/);
  });
  await step('Flask stopped: submit fails and the draft is kept', async () => {
    await stopServer();
    await click('submit');
    await until(async () => /not reachable/.test(await text('notice')), 'offline message');
    await counts(/^10 observed · .* 0 saved on server · 10 to submit/);
  });
  await step('browser restart: the draft persists', async () => {
    await browser.close();
    await startBrowser();
    popup = await browser.popup(extensionId);
    await counts(/^10 observed · .* 10 to submit/);
  });
  await step('Flask restarted: retry stores 10 businesses once', async () => {
    await startServer();
    await click('submit');
    await counts(/10 saved on server · 0 to submit · 0 rejected/);
    assert.deepStrictEqual(query('select count(*), sum(location_verified) from businesses'), [[10, 0]]);
    assert.deepStrictEqual(query('select count(*), sum(is_sponsored) from session_businesses'), [[10, 1]]);
    assert.deepStrictEqual(query("select count(*) from businesses where business_address like '%641012'"), [[1]]);
  });
  await step('resume reopens the search; resubmitting adds no duplicates', async () => {
    await click('resume');
    await mapsTab();
    await sleep(2500);
    await click('submit');
    await until(async () => /Submitted/.test(await text('notice')), 'submitted');
    assert.deepStrictEqual(query('select (select count(*) from businesses), (select count(*) from leads)'), [[10, 10]]);
  });
  await step('completion requires the reached-end confirmation', async () => {
    assert.strictEqual(await browser.evaluate(popup, `document.getElementById('complete').disabled`), true);
    const refused = await browser.evaluate(popup, `chrome.runtime.sendMessage({type:'STATE'}).then(s =>
      chrome.runtime.sendMessage({type:'COMPLETE', id:s.result.drafts[0].id}))`);
    assert.strictEqual(refused.ok, false);
    assert.deepStrictEqual(query('select status, reached_end from capture_sessions'), [['capturing', 0]]);
    await click('reached'); await click('complete');
    await until(async () => query('select status, reached_end from capture_sessions')[0][0] === 'completed', 'completed');
  });
  await step('a second capture of the same search creates no duplicate businesses', async () => {
    await until(() => browser.evaluate(popup, `!document.getElementById('start').disabled`), 'catalog');
    await choose('location', 'Gandhipuram'); await choose('phrase', 'Painting Contractors');
    await until(() => browser.evaluate(popup, `!document.getElementById('start').disabled`), 'start enabled');
    await click('start');
    await until(async () => query('select count(*) from capture_sessions')[0][0] === 2, 'second session');
    await counts(/^10 observed · .* 10 to submit/);
    await click('submit');
    await counts(/10 saved on server/);
    assert.deepStrictEqual(query('select (select count(*) from businesses), (select count(*) from leads), (select count(*) from session_businesses)'), [[10, 10, 20]]);
  });

  // --- Dashboard ---
  let dash;
  const openPage = async where => (await browser.cdp('Target.createTarget', { url: DASHBOARD + where })).targetId;
  const on = expression => browser.evaluate(dash, expression);
  const sees = (expression, what) => until(() => on(expression), what);
  const pick = (id, label) => sees(`(() => { const select = document.getElementById('${id}');
    const option = [...select.options].find(o => o.text === ${JSON.stringify(label)});
    if (!option) return false;
    if (select.value !== option.value) { select.value = option.value; select.dispatchEvent(new Event('change')); }
    return true; })()`, `${id}=${label}`);
  const mapsTabs = async () => (await browser.targets()).filter(t => t.url.startsWith('https://www.google.com/maps/'));
  const closeMaps = async () => { for (const tab of await mapsTabs()) await browser.cdp('Target.closeTarget', { targetId: tab.targetId }); };
  const sessions = () => query('select count(*) from capture_sessions')[0][0];

  await step('dashboard detects the extension', async () => {
    await closeMaps();
    dash = await openPage('/');
    await sees(`/extension 0\\.6\\.0 connected/.test(document.getElementById('extension')?.textContent)`, 'connected');
  });
  await step('dashboard Start opens Maps and the extension observes it', async () => {
    const before = sessions();
    await pick('district', 'Coimbatore'); await pick('location', 'Gandhipuram');
    await pick('service', 'Painting Services'); await pick('phrase', 'Painters');
    await sees(`!document.getElementById('start').disabled`, 'start enabled');
    await on(`document.getElementById('start').click()`);
    await sees(`/Capture started/.test(document.getElementById('request-text').textContent)`, 'started');
    await until(async () => (await mapsTabs()).length === 1, 'Maps tab');
    await sees(`/10 observed, 10 to submit/.test(document.getElementById('history').rows[0].textContent)`, 'draft counts');
    assert.strictEqual(sessions(), before + 1);
    assert.strictEqual(await on(`localStorage.getItem('tnscrap.pendingRequest')`), null);
  });
  await step('dashboard Resume reopens a closed capture without creating another', async () => {
    const before = sessions();
    await closeMaps();
    await sees(`!!document.getElementById('history').rows[0].querySelector('button')`, 'resume button');
    await on(`document.getElementById('history').rows[0].querySelector('button').click()`);
    await until(async () => (await mapsTabs()).length === 1, 'Maps tab');
    assert.strictEqual(sessions(), before);
  });
  await step('Flask stopped: the dashboard says so and Start is reported as failed', async () => {
    await stopServer();
    await sees(`!document.getElementById('server-error').hidden`, 'banner');
    await on(`document.getElementById('start').click()`);
    await sees(`/server did not answer/.test(document.getElementById('request-text').textContent)`, 'failure message');
    await startServer();
    await sees(`document.getElementById('server-error').hidden`, 'recovered');
  });
  await step('manage page adds, renames and deactivates a location', async () => {
    dash = await openPage('/manage');
    await pick('district', 'Coimbatore');
    await sees(`document.getElementById('locations').children.length > 50`, 'locations');
    await on(`(() => { const form = document.querySelector('form[data-kind=locations]');
      form.querySelector('input').value = 'Zeta Nagar'; form.requestSubmit(); })()`);
    const row = name => `[...document.querySelectorAll('#locations li')].find(li => li.querySelector('input').value === '${name}')`;
    await sees(`!!${row('Zeta Nagar')}`, 'added');
    await on(`(() => { const li = ${row('Zeta Nagar')}; li.querySelector('input').value = 'Zeta Colony'; li.querySelector('button').click(); })()`);
    await sees(`!!${row('Zeta Colony')}`, 'renamed');
    await on(`${row('Zeta Colony')}.querySelectorAll('button')[1].click()`);
    await sees(`/Activate/.test(${row('Zeta Colony')}?.textContent)`, 'deactivated');
    assert.deepStrictEqual(query("select name, active from locations where name like 'Zeta%'"), [['Zeta Colony', 0]]);
  });
  await step('leads page lists and filters', async () => {
    dash = await openPage('/leads');
    const summary = text => sees(`document.getElementById('summary')?.textContent.startsWith('${text}')`, text);
    await summary('10 lead(s)');
    const filter = (name, value) => on(`(() => { const input = document.querySelector('[name=${name}]');
      input.value = '${value}'; input.dispatchEvent(new Event('input', { bubbles: true })); })()`);
    await filter('sponsored', 'true'); await summary('1 lead(s)');
    await filter('sponsored', ''); await filter('location_verified', 'true'); await summary('0 lead(s)');
    await filter('location_verified', ''); await filter('q', 'Aadhis'); await summary('1 lead(s)');
  });
  await step('campaigns page shows totals and location states', async () => {
    dash = await openPage('/campaigns');
    await sees(`/Coimbatore \\+ Painting Services/.test(document.getElementById('campaigns').textContent)`, 'campaign');
    await sees(`/completed locations/.test(document.getElementById('campaigns').textContent) && /not started/.test(document.getElementById('campaigns').textContent)`, 'states');
    assert.strictEqual(await on(`document.getElementById('overall').textContent.includes('Unique businesses')`), true);
  });
  await step('without the extension the dashboard says so and blocks Start', async () => {
    await browser.close();
    await startBrowser(false);
    dash = await openPage('/');
    await sees(`/not detected/.test(document.getElementById('extension')?.textContent)`, 'warning');
    assert.strictEqual(await on(`document.getElementById('start').disabled`), true);
  });
  console.log(`${results.length} end-to-end steps passed`);
}

main().catch(error => { console.error('FAIL after', results.length, 'steps:', error.message); process.exitCode = 1; })
  .finally(async () => {
    await browser?.close().catch(() => {});
    await stopServer();
    fs.rmSync(WORK, { recursive: true, force: true }); // Holds business data from the samples.
  });
