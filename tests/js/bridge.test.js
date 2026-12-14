const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../extension/dashboard-bridge.js'), 'utf8');

function load(origin, pathname = '/', send = async () => ({ ok: true, result: {} })) {
  let listener = null;
  const posted = [], sent = [];
  const window = { addEventListener: (_, f) => { listener = f; }, postMessage: message => posted.push(message) };
  vm.runInNewContext(source, { window, location: { origin, pathname },
    chrome: { runtime: { sendMessage: message => { sent.push(message); return send(); } } } });
  const post = (data, extra = {}) => listener?.({ source: window, origin, data: { source: 'tnscrap-dashboard', messageId: 'm', ...data }, ...extra });
  return { installed: !!listener, post, posted, sent };
}

test('installed only on the dashboard capture page', () => {
  assert.ok(load('http://127.0.0.1:8765').installed);
  for (const [origin, page] of [['http://127.0.0.1:4200', '/'], ['http://127.0.0.1', '/'], ['http://127.0.0.1:8765', '/leads']]) {
    assert.ok(!load(origin, page).installed, origin + page);
  }
});

test('forwards only listed actions from the page itself', async () => {
  const bridge = load('http://127.0.0.1:8765');
  await bridge.post({ action: 'DISCARD' });
  await bridge.post({ action: 'PING' }, { source: {} });
  await bridge.post({ action: 'PING' }, { origin: 'https://evil.example' });
  await bridge.post({ action: 'PING', source: 'other' });
  assert.strictEqual(bridge.sent.length, 0);
  await bridge.post({ action: 'START', type: 'SUBMIT', location_id: 1 });
  assert.strictEqual(bridge.sent[0].type, 'DASHBOARD');
  assert.strictEqual(bridge.posted[0].messageId, 'm');
});

test('an orphaned bridge says so', async () => {
  const bridge = load('http://127.0.0.1:8765', '/', async () => { throw new Error('invalidated'); });
  await bridge.post({ action: 'PING' });
  assert.deepStrictEqual([bridge.posted[0].ok, bridge.posted[0].code], [false, 'RELOAD']);
});
