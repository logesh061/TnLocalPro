'use strict';
const PENDING = 'tnscrap.pendingRequest';
let connected = false, starting = false, watching = null, drawn = '';

const NOTICES = { info: 'notice notice-info', success: 'notice notice-success', warning: 'notice notice-warning', danger: 'notice notice-danger' };

const store = {
  get() { try { return JSON.parse(localStorage.getItem(PENDING)); } catch { return null; } },
  set(value) { try { value ? localStorage.setItem(PENDING, JSON.stringify(value)) : localStorage.removeItem(PENDING); } catch { /* Convenience only. */ } },
};

function say(text, kind = 'info') {
  $('request').className = NOTICES[kind];
  $('request-text').textContent = text;
  $('request').hidden = false;
}

function enableStart() {
  $('start').disabled = starting || !connected || !$('location').value || !$('phrase').value;
}

async function loadCatalog() {
  try {
    const active = rows => rows.filter(row => row.active);
    const [districts, services] = (await Promise.all([api('/districts'), api('/services')])).map(active);
    options($('district'), districts, 'name');
    options($('service'), services, 'name');
    const [locations, phrases] = (await Promise.all([
      $('district').value ? api('/locations?district_id=' + $('district').value) : [],
      $('service').value ? api('/search-phrases?service_id=' + $('service').value) : [],
    ])).map(active);
    options($('location'), locations, 'name');
    options($('phrase'), phrases, 'phrase');
  } catch (error) { showServerError(error.message); }
  enableStart();
}

async function checkExtension() {
  const answer = await bridge('PING', {}, 1500);
  connected = answer.ok;
  $('extension').className = connected ? NOTICES.success : NOTICES.warning;
  $('extension').textContent = connected ? `TnLocalPro extension ${answer.result.version} connected.`
    : answer.code === 'RELOAD' ? 'The extension was reloaded. Reload this page.'
    : 'TnLocalPro extension not detected. Load or enable it in this Chrome profile, then reload this page. Captures can also be started from its popup.';
  enableStart();
}

function outcome(result) {
  if (result.state === 'done') {
    say('Capture started. A Google Maps tab was opened; scroll it yourself.', 'success');
    watching = { id: result.captureId, since: Date.now() };
    store.set(null);
  } else if (result.state === 'failed') {
    const retry = result.captureId ? ' The capture was kept: use Resume in the history below.' : '';
    say((result.error || 'The capture could not be started.') + retry, 'danger');
    store.set(null);
  } else {
    say('The result of your last Start is unknown. Check the history below before starting again.', 'warning');
  }
}

async function recover() {
  const pending = store.get();
  if (!pending || starting) return;
  const answer = await bridge('REQUEST_STATUS', { requestId: pending.requestId }, 20000);
  if (!answer.ok) return say('A Start request is unconfirmed and the extension is not answering. Check the history before retrying.', 'warning');
  if (answer.result.state === 'none') {
    say('Your last Start never reached the extension. Press Start capture again.', 'warning');
    store.set(null);
  } else outcome(answer.result);
}

async function start() {
  starting = true;
  watching = null;
  enableStart();
  const request = { requestId: crypto.randomUUID(), location_id: Number($('location').value), search_phrase_id: Number($('phrase').value) };
  store.set(request); // Kept until the outcome is known, even if this page is closed.
  say('Starting…');
  const answer = await bridge('START', request, 25000);
  starting = false;
  if (answer.ok) outcome(answer.result);
  else {
    say('No answer from the extension. Checking what happened…', 'warning');
    await recover();
  }
  enableStart();
  await refresh();
}

async function resume(captureId) {
  const answer = await bridge('RESUME', { captureId }, 25000);
  if (answer.ok) {
    say('Search reopened.', 'success');
    watching = { id: captureId, since: Date.now() };
  } else say(answer.error || 'The extension did not answer. Nothing was changed on the server.', 'danger');
  await refresh();
}

async function refresh() {
  let sessions;
  try { sessions = await api('/capture-sessions?limit=200'); }
  catch (error) { showServerError(error.message); return; }
  const answer = connected ? await bridge('CAPTURES') : { ok: false };
  const drafts = new Map((answer.ok ? answer.result : []).map(draft => [draft.id, draft]));

  const watched = watching && drafts.get(watching.id);
  if (watched?.observing) {
    if (watched.warning) say(watched.warning, 'warning'); else watching = null;
  } else if (watched && Date.now() - watching.since > 20000) {
    say('The Maps tab is not being observed. It may have failed to load or been closed. Use Resume.', 'warning');
  }

  const snapshot = JSON.stringify([sessions, [...drafts.values()]]);
  if (snapshot === drawn) return; // Avoid replacing buttons under the pointer.
  drawn = snapshot;
  $('history').replaceChildren(...sessions.map(session => {
    const draft = drafts.get(session.id);
    const status = draft?.status === 'finishing' ? 'completion unconfirmed' : session.status === 'incomplete' ? 'paused' : session.status;
    const canResume = draft && session.status !== 'completed' && !['completed', 'finishing'].includes(draft.status);
    const button = canResume && el('button', { className: 'btn btn-secondary btn-small', onclick: () => resume(session.id) }, 'Resume');
    return el('tr', {},
      el('td', { className: 'whitespace-nowrap' }, new Date(session.created_at).toLocaleString()),
      el('td', {}, el('div', { className: 'font-medium' }, session.search_location), el('div', { className: 'text-xs text-slate-500' }, session.district)),
      el('td', { className: 'min-w-[16rem]' }, el('div', {}, session.service), el('div', { className: 'text-xs text-slate-500' }, session.search_query)),
      el('td', {}, badge(status)),
      el('td', { className: 'font-semibold tabular-nums' }, String(session.saved_count)),
      el('td', { className: 'text-xs text-slate-500' }, draft ? `${draft.total} observed, ${draft.pending} to submit, ${draft.rejected} rejected` : (connected ? 'none' : 'unknown')),
      el('td', { className: 'text-right' }, button));
  }));
  if (!sessions.length) $('history').append(el('tr', {}, el('td', { colSpan: 7, className: 'empty' }, 'No captures yet.')));
}

for (const id of ['district', 'service']) $(id).addEventListener('change', loadCatalog);
$('start').addEventListener('click', start);
$('dismiss').addEventListener('click', () => { $('request').hidden = true; watching = null; store.set(null); });

(async () => {
  await Promise.all([loadCatalog(), checkExtension()]);
  await recover();
  await refresh();
  let busy = false;
  setInterval(async () => {
    if (busy) return;
    busy = true;
    await checkExtension();
    if (!$('location').value || !$('phrase').value) await loadCatalog();
    await refresh();
    busy = false;
  }, 3000);
})();
