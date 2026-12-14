'use strict';
const $ = id => document.getElementById(id);
let drafts = [], selected = null, busy = false, catalogFailed = false;

async function send(type, details = {}) {
  const response = await chrome.runtime.sendMessage({ type, ...details });
  if (!response?.ok) throw new Error(response?.error || 'The extension is unavailable. Reload it.');
  return response.result;
}
const notice = text => { $('notice').textContent = text; };

function fill(select, rows, field) {
  const previous = select.value;
  select.replaceChildren(...rows.map(row => new Option(row[field], row.id)));
  if (rows.some(row => String(row.id) === previous)) select.value = previous;
}

async function loadCatalog() {
  try {
    let data = await send('CATALOG', { district_id: $('district').value, service_id: $('service').value });
    const complete = $('district').value && $('service').value;
    fill($('district'), data.districts, 'name');
    fill($('service'), data.services, 'name');
    if (!complete) data = await send('CATALOG', { district_id: $('district').value, service_id: $('service').value });
    fill($('location'), data.locations, 'name');
    fill($('phrase'), data.phrases, 'phrase');
    $('start').disabled = !$('location').value || !$('phrase').value;
    if (catalogFailed) notice('');
    catalogFailed = false;
  } catch (error) {
    catalogFailed = true;
    $('start').disabled = true;
    notice(error.message);
  }
}

function render() {
  const draft = drafts.find(item => item.id === selected);
  $('picker').hidden = !drafts.length;
  const options = drafts.map(item => new Option(`${item.search_location} · ${item.service} · ${item.status}`, item.id));
  if (options.map(o => o.value + o.text).join() !== [...$('draft').options].map(o => o.value + o.text).join()) $('draft').replaceChildren(...options);
  $('draft').value = selected ?? '';
  $('panel').hidden = !draft;
  if (!draft) return;
  $('query').textContent = `${draft.search_query} (${draft.status})`;
  $('counts').textContent = `${draft.total} observed · ${draft.withPhone} with phone · ${draft.sponsored} sponsored · ${draft.saved} saved on server · ${draft.pending} to submit · ${draft.rejected} rejected`;
  const warning = [draft.last_error, draft.warning, draft.rejection && 'Rejected: ' + draft.rejection].filter(Boolean).join(' ');
  $('warning').textContent = warning;
  $('warning').hidden = !warning;
  const done = draft.status === 'completed';
  $('resume').disabled = busy || done || draft.status === 'finishing';
  $('submit').disabled = busy || done;
  $('pause').disabled = busy || done || draft.status === 'finishing';
  $('reached').disabled = done;
  $('complete').disabled = busy || done || !$('reached').checked;
  $('export').disabled = $('discard').disabled = busy;
}

function select(id) {
  if (id !== selected) $('reached').checked = false; // Confirmation is per capture.
  selected = id;
}

async function refresh() {
  try {
    const state = await send('STATE');
    drafts = state.drafts;
    if (!drafts.some(item => item.id === selected)) select(state.activeId ?? drafts[0]?.id ?? null);
    render();
  } catch (error) { notice(error.message); }
}

async function act(type, details, done) {
  if (busy) return;
  busy = true;
  render();
  notice('Working…');
  try { await send(type, { id: selected, ...details }); notice(done); }
  catch (error) { notice(error.message); }
  busy = false;
  await refresh();
}

for (const id of ['district', 'service']) $(id).addEventListener('change', loadCatalog);
$('draft').addEventListener('change', () => { select($('draft').value); render(); });
$('reached').addEventListener('change', render);
$('start').addEventListener('click', async () => {
  $('start').disabled = true;
  try {
    const { id } = await send('START', { location_id: $('location').value, search_phrase_id: $('phrase').value });
    select(id);
    notice('Capture started. Scroll the results yourself.');
  } catch (error) { notice(error.message); }
  $('start').disabled = false;
  await refresh();
});
$('resume').addEventListener('click', () => act('RESUME', {}, 'Search opened.'));
$('submit').addEventListener('click', () => act('SUBMIT', {}, 'Submitted.'));
$('pause').addEventListener('click', () => act('PAUSE', {}, 'Saved as incomplete. You can resume it later.'));
$('complete').addEventListener('click', () => act('COMPLETE', { reached_end: $('reached').checked }, 'Capture completed.'));
$('discard').addEventListener('click', () => {
  const draft = drafts.find(item => item.id === selected);
  if (draft && confirm(`Discard this local draft? ${draft.pending + draft.rejected} listing(s) not saved on the server will be lost.`)) act('DISCARD', {}, 'Draft discarded.');
});
$('export').addEventListener('click', async () => {
  try {
    const data = await send('EXPORT', { id: selected });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
    link.download = `tnscrap-draft-${selected}.json`;
    link.click();
    URL.revokeObjectURL(link.href);
  } catch (error) { notice(error.message); }
});
loadCatalog();
refresh();
setInterval(() => {
  if (busy) return;
  refresh();
  if (catalogFailed) loadCatalog(); // The server may have been started meanwhile.
}, 2000);
