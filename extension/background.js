// Service worker: capture sessions, tab pairing, draft storage and submission.
importScripts('maps-parser.js', 'api.js', 'drafts.js');

const queues = new Map();
function serial(name, task) {
  const next = (queues.get(name) || Promise.resolve()).catch(() => {}).then(task);
  queues.set(name, next);
  next.finally(() => { if (queues.get(name) === next) queues.delete(name); }).catch(() => {});
  return next;
}
const read = async name => (await chrome.storage.local.get(name))[name];
async function save(draft) {
  draft.updated_at = Date.now();
  await chrome.storage.local.set({ ['draft:' + draft.id]: draft });
}
const ready = chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });

const fromPopup = sender => sender.id === chrome.runtime.id && sender.url?.split(/[?#]/)[0] === chrome.runtime.getURL('popup.html');
const fromMaps = sender => sender.id === chrome.runtime.id && !!sender.tab && !!TnMaps.mapsUrl(sender.url || sender.tab.url);

async function pairedTabs(draftId) {
  const all = await chrome.storage.local.get(null);
  return Object.entries(all).filter(([name, id]) => name.startsWith('tab:') && id === draftId).map(([name]) => Number(name.slice(4)));
}

function usable(records) {
  return (Array.isArray(records) ? records.slice(0, 200) : []).filter(record => record &&
    typeof record.business_name === 'string' && record.business_name.length <= 250 && TnMaps.mapsUrl(record.maps_url));
}

async function open(draft) {
  for (const tabId of await pairedTabs(draft.id)) {
    try { await chrome.storage.local.remove('seen:' + tabId); await chrome.tabs.update(tabId, { active: true }); await chrome.tabs.reload(tabId); return; }
    catch { await chrome.storage.local.remove('tab:' + tabId); }
  }
  // Pair before the page loads so its content script finds the pairing.
  const tab = await chrome.tabs.create({ url: 'about:blank' });
  await chrome.storage.local.set({ ['tab:' + tab.id]: draft.id });
  await chrome.tabs.update(tab.id, { url: draft.maps_url });
}

async function snapshot(draft) {
  for (const tabId of await pairedTabs(draft.id)) {
    try {
      const reply = await chrome.tabs.sendMessage(tabId, { type: 'SNAPSHOT', capture_id: draft.id });
      if (reply?.capture_id === draft.id) TnDrafts.merge(draft, usable(reply.records));
    } catch { /* Closed tab: what was already saved stays. */ }
  }
}

async function upload(draft) {
  let batch;
  while ((batch = TnDrafts.nextBatch(draft, () => crypto.randomUUID()))) {
    await save(draft); // Persist the retry payload before sending it.
    const receipt = await TnApi.request(`/capture-sessions/${draft.id}/batches`,
      { method: 'POST', body: batch, token: draft.token });
    TnDrafts.acknowledge(draft, batch, receipt);
    await save(draft);
  }
}

// action: 'submit' (keep capturing), 'pause' (finish incomplete) or 'complete'.
async function send(draft, action, reachedEnd) {
  if (draft.status === 'completed') throw new Error('This capture is already completed.');
  if (action === 'complete' && reachedEnd !== true) throw new Error('Confirm that you reached the end of the results first.');
  try {
    if (draft.status === 'capturing') await snapshot(draft);
    await save(draft);
    await upload(draft);
    if (action !== 'submit') {
      const previous = draft.status;
      if (action === 'complete') { draft.status = 'finishing'; await save(draft); }
      try {
        await TnApi.request(`/capture-sessions/${draft.id}/finish`, {
          method: 'POST', token: draft.token,
          body: { status: action === 'complete' ? 'completed' : 'incomplete', reached_end: action === 'complete' },
        });
      } catch (error) {
        // A clear refusal leaves the capture open. With no answer the server may have
        // completed it, so it stays "finishing" until a retry settles it.
        if (error.status) draft.status = previous === 'finishing' ? 'capturing' : previous;
        throw error;
      }
      draft.status = action === 'complete' ? 'completed' : 'paused';
    }
    draft.last_error = null;
    await save(draft);
    return TnDrafts.stats(draft);
  } catch (error) {
    draft.last_error = error.message;
    await save(draft);
    console.warn('TnLocalPro submission failed:', error.status ?? '', error.message);
    throw error;
  }
}

async function catalog({ district_id: district, service_id: service }) {
  const active = rows => rows.filter(row => row.active);
  const [districts, services, locations, phrases] = await Promise.all([
    TnApi.request('/districts'), TnApi.request('/services'),
    district ? TnApi.request('/locations?district_id=' + Number(district)) : [],
    service ? TnApi.request('/search-phrases?service_id=' + Number(service)) : [],
  ]);
  return { districts: active(districts), services: active(services), locations: active(locations), phrases: active(phrases) };
}

async function fromContent(message, sender) {
  const draftId = await read('tab:' + sender.tab.id);
  if (!draftId) return null;
  return serial(draftId, async () => {
    const draft = await read('draft:' + draftId);
    if (!draft) return null;
    if (message.type === 'PAIRING') await chrome.storage.local.set({ ['seen:' + sender.tab.id]: draft.id });
    if (message.type === 'PAIRING') return { id: draft.id, search_query: draft.search_query };
    if (message.type !== 'OBSERVE' || message.capture_id !== draft.id) return null;
    if (draft.status !== 'capturing') return { active: false };
    TnDrafts.merge(draft, usable(message.records));
    draft.warning = typeof message.warning === 'string' ? message.warning.slice(0, 300) : null;
    await save(draft);
    await chrome.action.setBadgeText({ tabId: sender.tab.id, text: String(TnDrafts.stats(draft).total) }).catch(() => {});
    return { active: true };
  });
}

async function activeDraftId() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab ? (await read('tab:' + tab.id)) ?? null : null;
}

// Used by the popup and the dashboard. The draft is saved before the tab is opened.
async function startCapture(locationId, phraseId, onCreated = async () => {}) {
  const session = await TnApi.request('/capture-sessions', {
    method: 'POST', body: { location_id: Number(locationId), search_phrase_id: Number(phraseId) },
  });
  const draft = TnDrafts.create(session);
  await save(draft);
  await onCreated(draft.id);
  await open(draft);
  return draft.id;
}

const DASHBOARD_ORIGIN = 'http://127.0.0.1:8765';
function fromDashboardPage(sender) {
  try {
    const url = new URL(sender.url);
    return sender.id === chrome.runtime.id && !!sender.tab && url.origin === DASHBOARD_ORIGIN && url.pathname === '/';
  } catch { return false; }
}

// Each Start is recorded under the page's request id before anything happens, so a repeat
// returns the first result instead of creating a second capture.
async function dashboardStart({ requestId, location_id: locationId, search_phrase_id: phraseId }) {
  const name = 'req:' + requestId;
  const earlier = await read(name);
  if (earlier) return earlier;
  const all = await chrome.storage.local.get(null);
  await chrome.storage.local.remove(Object.keys(all).filter(key => key.startsWith('req:') && Date.now() - all[key].at > 7 * 864e5));
  const record = { state: 'working', at: Date.now() };
  const keep = () => chrome.storage.local.set({ [name]: record });
  await keep();
  try {
    await startCapture(locationId, phraseId, async id => { record.captureId = id; await keep(); });
    record.state = 'done';
  } catch (error) {
    record.state = 'failed';
    record.error = record.captureId ? 'The Google Maps tab could not be opened.'
      : error.status === 0 ? 'The local TnLocalPro server did not answer. Check the history before retrying.' : error.message;
  }
  await keep();
  return record;
}

async function fromDashboard(message) {
  if (message.type !== 'DASHBOARD') throw new Error('Unknown action.');
  if (message.action === 'PING') return { version: chrome.runtime.getManifest().version };
  if (message.action === 'START' || message.action === 'REQUEST_STATUS') {
    if (!/^[\w-]{8,64}$/.test(message.requestId)) throw new Error('Invalid request id.');
    // Serialised per request: a status query waits for a Start still running.
    return serial('req:' + message.requestId, async () => message.action === 'START'
      ? dashboardStart(message) : (await read('req:' + message.requestId)) ?? { state: 'none' });
  }
  if (message.action === 'RESUME') {
    if (typeof message.captureId !== 'string') throw new Error('Invalid capture id.');
    return fromUser({ type: 'RESUME', id: message.captureId });
  }
  if (message.action === 'CAPTURES') {
    const all = await chrome.storage.local.get(null);
    const observed = new Set(Object.entries(all).filter(([key]) => key.startsWith('seen:')).map(([, id]) => id));
    return Object.entries(all).filter(([key]) => key.startsWith('draft:')).map(([, draft]) => ({
      id: draft.id, status: draft.status, warning: draft.warning, observing: observed.has(draft.id), ...TnDrafts.stats(draft),
    }));
  }
  throw new Error('Unknown action.');
}

async function fromUser(message) {
  if (message.type === 'CATALOG') return catalog(message);
  if (message.type === 'STATE') {
    const all = await chrome.storage.local.get(null);
    const drafts = Object.entries(all).filter(([name]) => name.startsWith('draft:'))
      .map(([, draft]) => draft).sort((a, b) => b.created_at - a.created_at)
      .map(draft => ({
        id: draft.id, district: draft.district, search_location: draft.search_location, service: draft.service,
        search_query: draft.search_query, status: draft.status, last_error: draft.last_error, warning: draft.warning,
        rejection: Object.values(draft.rejected)[0]?.error ?? null, ...TnDrafts.stats(draft),
      }));
    return { drafts, activeId: await activeDraftId() };
  }
  if (message.type === 'START') {
    return { id: await startCapture(message.location_id, message.search_phrase_id) };
  }
  return serial(message.id, async () => {
    const draft = await read('draft:' + message.id);
    if (!draft) throw new Error('Draft not found.');
    if (message.type === 'RESUME') {
      if (draft.status === 'completed' || draft.status === 'finishing') throw new Error('This capture can no longer collect listings.');
      draft.status = 'capturing';
      await save(draft);
      await open(draft);
      return {};
    }
    if (message.type === 'SUBMIT') return send(draft, 'submit');
    if (message.type === 'PAUSE') return send(draft, 'pause');
    if (message.type === 'COMPLETE') return send(draft, 'complete', message.reached_end);
    if (message.type === 'EXPORT') return { search_query: draft.search_query, records: Object.values(draft.records) };
    if (message.type === 'DISCARD') {
      const tabs = await pairedTabs(draft.id);
      await chrome.storage.local.remove(['draft:' + draft.id, ...tabs.map(tabId => 'tab:' + tabId)]);
      return {};
    }
    throw new Error('Unknown action.');
  });
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  const handler = fromPopup(sender) ? fromUser : fromMaps(sender) ? fromContent
    : fromDashboardPage(sender) ? fromDashboard : null;
  if (!handler) return false;
  ready.then(() => handler(message, sender)).then(
    result => respond({ ok: true, result }),
    error => respond({ ok: false, error: error.message || 'Action failed. Your draft is kept.' }));
  return true;
});

// Tab ids are not stable across browser restarts. Drafts are untouched.
chrome.runtime.onStartup.addListener(async () => {
  const all = await chrome.storage.local.get(null);
  await chrome.storage.local.remove(Object.keys(all).filter(name => name.startsWith('tab:') || name.startsWith('seen:')));
});
chrome.tabs.onRemoved.addListener(tabId => chrome.storage.local.remove(['tab:' + tabId, 'seen:' + tabId]));
