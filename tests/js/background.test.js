// background.js with an in-memory chrome and a scripted server.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { randomUUID } = require('node:crypto');

function boot(server, tabs = {}) {
  const store = {};
  let listener;
  const event = { addListener() {} };
  const chrome = {
    storage: { local: {
      setAccessLevel: async () => {},
      get: async name => structuredClone(name === null ? store : { [name]: store[name] }),
      set: async values => Object.assign(store, structuredClone(values)),
      remove: async names => [names].flat().forEach(name => delete store[name]),
    } },
    runtime: { id: 'x', getURL: file => 'chrome-extension://x/' + file, onStartup: event, onMessage: { addListener: f => { listener = f; } } },
    tabs: { onRemoved: event, query: async () => [], sendMessage: async () => null,
      create: async () => ({ id: 7 }), update: async () => ({}), reload: async () => {}, ...tabs },
    action: {},
  };
  const context = vm.createContext({ chrome, console: { warn() {} }, URL, AbortSignal, structuredClone, setTimeout,
    crypto: { randomUUID },
    fetch: async (url, options) => {
      const [status, body] = server(url.split('/api/v1')[1], options.body && JSON.parse(options.body));
      if (!status) throw new TypeError('offline');
      return { ok: status < 300, status, json: async () => body };
    } });
  const load = file => vm.runInContext(fs.readFileSync(path.join(__dirname, '../../extension', file), 'utf8'), context);
  context.importScripts = (...files) => files.forEach(load);
  load('background.js');
  const popup = (type, details) => new Promise(resolve =>
    listener({ type, id: 's', ...details }, { id: 'x', url: 'chrome-extension://x/popup.html' }, resolve));
  store['draft:s'] = context.TnDrafts.create({ id: 's', token: 't' }, 1);
  context.TnDrafts.merge(store['draft:s'], [{ business_name: 'A', maps_url: 'https://www.google.com/maps/place/a' }]);
  const dashboard = (action, details = {}, url = 'http://127.0.0.1:8765/') => new Promise(resolve => {
    if (listener({ type: 'DASHBOARD', action, ...details }, { id: 'x', url, tab: { id: 3 } }, resolve) === false) resolve(null);
  });
  return { store, popup, dashboard, listener: () => listener };
}
const receipt = body => [200, { accepted: body.records.map((_, index) => ({ index })), rejected: [] }];

test('failed submissions keep the draft; the retry reuses key and payload', async () => {
  let mode = 0;
  const seen = [];
  const { store, popup } = boot((url, body) => {
    seen.push(body);
    return mode === 0 ? [0] : mode === 500 ? [500, {}] : receipt(body);
  });
  for (mode of [0, 500]) {
    assert.strictEqual((await popup('SUBMIT')).ok, false);
    assert.strictEqual(Object.keys(store['draft:s'].records).length, 1);
    assert.strictEqual(store['draft:s'].queue.length, 1);
  }
  mode = 200;
  assert.strictEqual((await popup('SUBMIT')).result.saved, 1);
  assert.strictEqual(new Set(seen.map(body => JSON.stringify(body))).size, 1);
});

test('completion needs explicit confirmation', async () => {
  const calls = [];
  const { store, popup } = boot((url, body) => { calls.push(url); return url.endsWith('/batches') ? receipt(body) : [200, {}]; });
  for (const reached_end of [undefined, false, 'true']) assert.strictEqual((await popup('COMPLETE', { reached_end })).ok, false);
  await popup('SUBMIT');
  await popup('PAUSE');
  assert.strictEqual(store['draft:s'].status, 'paused');
  assert.strictEqual(calls.filter(url => url.endsWith('/finish')).length, 1);
  assert.strictEqual((await popup('COMPLETE', { reached_end: true })).ok, true);
  assert.strictEqual(store['draft:s'].status, 'completed');
});

test('a lost completion reply stays retryable; a refusal reopens', async () => {
  let finish = [0];
  const { store, popup } = boot((url, body) => url.endsWith('/batches') ? receipt(body) : finish);
  await popup('COMPLETE', { reached_end: true });
  assert.strictEqual(store['draft:s'].status, 'finishing');
  finish = [400, { detail: 'no' }];
  await popup('COMPLETE', { reached_end: true });
  assert.strictEqual(store['draft:s'].status, 'capturing');
  finish = [200, {}];
  await popup('COMPLETE', { reached_end: true });
  assert.strictEqual(store['draft:s'].status, 'completed');
});

test('web pages cannot drive the extension', () => {
  const { listener } = boot(() => [0]);
  assert.strictEqual(listener()({ type: 'DISCARD', id: 's' }, { id: 'x', url: 'https://evil.example/', tab: { id: 1 } }, () => {}), false);
});

const session = [201, { id: 'new1', token: 'secret', maps_url: 'https://www.google.com/maps/search/q/', search_query: 'q' }];
const request = { requestId: 'request-0001', location_id: 1, search_phrase_id: 2 };

test('dashboard: only the exact local page is heard', async () => {
  const { dashboard } = boot(() => session);
  for (const url of ['http://127.0.0.1:4200/', 'http://localhost:8765/', 'http://127.0.0.1:8765/leads', 'https://evil.example/']) {
    assert.strictEqual(await dashboard('PING', {}, url), null, url);
  }
  for (const action of ['SUBMIT', 'DISCARD', 'COMPLETE', 'EXPORT']) {
    assert.strictEqual((await dashboard(action, { captureId: 's' })).ok, false, action);
  }
});

test('dashboard: a repeated Start creates one capture and never reveals the token', async () => {
  let created = 0;
  const { dashboard } = boot(() => { created++; return session; });
  const [first, second] = await Promise.all([dashboard('START', request), dashboard('START', request)]);
  const status = await dashboard('REQUEST_STATUS', request);
  assert.strictEqual(created, 1);
  for (const answer of [first, second, status]) assert.deepStrictEqual([answer.result.state, answer.result.captureId], ['done', 'new1']);
  assert.ok(!JSON.stringify([first, status, await dashboard('CAPTURES')]).includes('secret'));
  assert.strictEqual((await dashboard('REQUEST_STATUS', { requestId: 'never-sent-1' })).result.state, 'none');
});

test('dashboard: server down and tab failure are reported and remembered', async () => {
  let down = boot(() => [0]);
  let answer = (await down.dashboard('START', request)).result;
  assert.deepStrictEqual([answer.state, answer.captureId], ['failed', undefined]);
  assert.match(answer.error, /server did not answer/);
  const broken = boot(() => session, { create: async () => { throw new Error('no window'); } });
  answer = (await broken.dashboard('START', request)).result;
  assert.deepStrictEqual([answer.state, answer.captureId], ['failed', 'new1']);
  assert.ok(broken.store['draft:new1'], 'the draft is kept for Resume');
  assert.match((await broken.dashboard('RESUME', { captureId: 'missing' })).error, /Draft not found/);
});
