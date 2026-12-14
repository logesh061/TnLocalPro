'use strict';
const SIZE = 25;
let page = 1, latest = 0, timer, sort = 'id', order = 'asc';
const form = $('filters');
const dialog = $('manage'), manageForm = $('manage-form');
let editing = null;

const TONES = {
  'Painting Contractor': 'green', 'Related Business': 'blue', 'Paint Shop': 'violet', Unrelated: 'grey', Uncertain: 'amber',
  'Not Verified': 'grey', Verified: 'green', Rejected: 'red',
  'Not Contacted': 'grey', Contacted: 'blue', Interested: 'violet', Approved: 'green',
  High: 'red', Medium: 'amber', Low: 'grey',
};
const tag = value => el('span', { className: `badge badge-${TONES[value] || 'grey'}` }, value);
const CARDS = [['total', 'Total providers'], ['with_phone', 'With phone numbers'], ['without_phone', 'Without phone numbers'],
  ['possible_duplicates', 'Possible duplicates'], ['relevant_painting_contractors', 'Relevant painting contractors'],
  ['verified', 'Verified providers'], ['interested', 'Interested providers']];

async function summary() {
  const data = await api('/leads/summary');
  $('cards').replaceChildren(...CARDS.map(([key, label]) => el('div', { className: 'stat' },
    el('div', { className: 'stat-value' }, String(data[key])), el('div', { className: 'stat-label' }, label))));
}

// Filter panel: an accordion of categories, one open at a time. Radios and selects carry the
// filter values, so the form itself is the single source of truth (FormData reads them).
const radio = (name, label, choices) => ({ name, label, choices });
const GROUPS = [
  { title: 'Service relevance', icon: 'M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8ZM7.5 7.5h.01',
    fields: [radio('relevance', 'Relevance', ['Painting Contractor', 'Related Business', 'Paint Shop', 'Unrelated', 'Uncertain'])] },
  { title: 'Verification', icon: 'M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6l-8-3Zm-3 9 2 2 4-4',
    fields: [radio('verification', 'Verification status', ['Not Verified', 'Verified', 'Rejected'])] },
  { title: 'Onboarding', icon: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm13 10v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8',
    fields: [radio('onboarding', 'Onboarding status', ['Not Contacted', 'Contacted', 'Interested', 'Approved']),
             radio('priority', 'Contact priority', ['High', 'Medium', 'Low'])] },
  { title: 'Contact details', icon: 'M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1 1 .4 1.9.7 2.8a2 2 0 0 1-.5 2.1L8.1 9.9a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.8.7a2 2 0 0 1 1.7 2Z',
    fields: [radio('has_phone', 'Phone', [['true', 'Has Phone'], ['false', 'No Phone']]),
             radio('has_website', 'Website', [['true', 'Has Website'], ['false', 'No Website']])] },
  { title: 'Location & duplicates', icon: 'M12 21s7-5.7 7-11a7 7 0 1 0-14 0c0 5.3 7 11 7 11Zm0-8.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z',
    fields: [radio('location', 'Business location', ['Palladam', 'Other']),
             radio('duplicate', 'Duplicate status', [['Unique', 'Unique'], ['Possible Duplicate', 'Possible Duplicate']])] },
  { title: 'Collection', icon: 'M4 7h10m4 0h2M4 17h4m4 0h8M16 5v4M10 15v4',
    fields: [{ name: 'district_id', label: 'Searched district', select: true }, { name: 'search_location_id', label: 'Searched location', select: true },
             { name: 'service_id', label: 'Service', select: true },
             { name: 'status', label: 'Collection status', choices: ['New', 'Verified', 'Qualified', 'Rejected'], select: true },
             { name: 'sponsored', label: 'Sponsored', choices: [['true', 'Only sponsored'], ['false', 'Hide sponsored']], select: true },
             { name: 'location_verified', label: 'Business location check', choices: [['true', 'Verified'], ['false', 'Unverified']], select: true }] },
];
const FIELDS = GROUPS.flatMap(group => group.fields);
const svg = (path, className) => {
  const node = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  node.setAttribute('viewBox', '0 0 24 24');
  node.setAttribute('class', className);
  for (const [key, value] of Object.entries({ fill: 'none', stroke: 'currentColor', 'stroke-width': '1.8', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) node.setAttribute(key, value);
  const shape = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  shape.setAttribute('d', path);
  node.append(shape);
  return node;
};

function fieldControl(field) {
  const wrap = el('div', {}, el('div', { className: 'facet-label' }, field.label));
  if (!field.select) {
    const items = [['', 'All'], ...field.choices.map(choice => Array.isArray(choice) ? choice : [choice, choice])];
    wrap.append(el('div', { className: 'opts', role: 'radiogroup' },
      ...items.map(([value, text]) => {
        const input = el('input', { type: 'radio', name: field.name, value });
        input.checked = value === '';
        return el('label', { className: 'opt' }, input, text);
      })));
    return wrap;
  }
  const select = el('select', { name: field.name, className: 'field' }, new Option('All', ''),
    ...(field.choices || []).map(choice => Array.isArray(choice) ? new Option(choice[1], choice[0]) : new Option(choice, choice)));
  wrap.append(select);
  return wrap;
}

function buildFilters() {
  $('filter-groups').replaceChildren(...GROUPS.map(group => {
    const body = el('div', { className: 'facet-body' }, ...group.fields.map(fieldControl));
    body.hidden = true;
    const badge = el('span', { className: 'facet-badge' });
    badge.hidden = true;
    const head = el('button', { type: 'button', className: 'facet' }, svg(group.icon, 'h-4 w-4 shrink-0'),
      el('span', { className: 'facet-title' }, group.title), badge, svg('m9 6 6 6-6 6', 'facet-caret'));
    head.setAttribute('aria-expanded', 'false');
    group.head = head; group.body = body; group.badge = badge;
    head.addEventListener('click', () => openGroup(group));
    return el('div', {}, head, body);
  }));
}

function openGroup(chosen) {
  const reopen = chosen.body.hidden; // The open one closes when clicked again.
  GROUPS.forEach(group => {
    const open = group === chosen && reopen;
    group.body.hidden = !open;
    group.head.setAttribute('aria-expanded', String(open));
    group.head.classList.toggle('facet-on', open);
  });
}

const filterValue = name => form.elements[name]?.value || '';

function syncFilters() {
  let total = 0;
  GROUPS.forEach(group => {
    const used = group.fields.filter(field => filterValue(field.name)).length;
    total += used;
    group.badge.textContent = String(used);
    group.badge.hidden = !used;
  });
  document.querySelectorAll('.opt').forEach(label => {
    label.classList.toggle('opt-on', label.firstChild.checked && label.firstChild.value !== '');
  });
  $('filter-count').textContent = String(total);
  $('filter-count').hidden = total === 0;
  $('filter-toggle').classList.toggle('filter-btn-on', total > 0);
  $('filter-clear').disabled = total === 0 && !filterValue('q');
}

function setPanel(open) {
  $('filter-panel').hidden = !open;
  $('filter-toggle').setAttribute('aria-expanded', String(open));
}

function showSort() {
  document.querySelectorAll('th[aria-sort]').forEach(th => {
    const mine = th.querySelector('.sort').dataset.sort === sort;
    th.setAttribute('aria-sort', mine ? (order === 'asc' ? 'ascending' : 'descending') : 'none');
  });
}

async function load() {
  syncFilters();
  const mine = ++latest; // A slow earlier response must not overwrite a newer one.
  const query = new URLSearchParams([...new FormData(form)].filter(([, value]) => value));
  query.set('page', page);
  if (sort !== 'id') { query.set('sort', sort); query.set('order', order); }
  query.set('page_size', SIZE);
  const exportQuery = new URLSearchParams(query);
  exportQuery.delete('page');
  exportQuery.delete('page_size');
  $('export').href = '/api/v1/leads/export.csv?' + exportQuery;
  try {
    const data = await api('/leads?' + query);
    if (mine !== latest) return;
    const pages = Math.max(1, Math.ceil(data.total / SIZE));
    if (page > pages) { page = pages; return load(); }
    showSort();
    $('summary').textContent = `${data.total} provider(s). Page ${page} of ${pages}.`;
    $('previous').disabled = page <= 1;
    $('next').disabled = page >= pages;
    $('leads').replaceChildren(...data.items.map(lead => el('tr', {},
      el('td', { className: 'min-w-[11rem]' }, el('div', { className: 'font-medium text-indigo-700 hover:underline' }, link(lead.maps_url, lead.business_name) || lead.business_name),
        el('div', { className: 'mt-1 flex flex-wrap items-center gap-1.5 text-xs text-slate-500' }, lead.category || '',
          lead.is_sponsored === true && el('span', { className: 'badge badge-amber' }, 'Sponsored'),
          lead.possible_duplicate && el('span', { className: 'badge badge-red' }, 'Possible duplicate'),
          lead.in_local_area && el('span', { className: 'badge badge-blue' }, 'Palladam'))),
      el('td', { className: 'whitespace-nowrap tabular-nums' }, ...(lead.phones.length ? lead.phones : [lead.phone || '—']).map(number => el('div', {}, number))),
      el('td', { className: 'text-indigo-700 hover:underline' }, link(lead.website, 'Open') || '—'),
      el('td', { className: 'min-w-[12rem]' }, el('div', {}, lead.business_address || '—'),
        el('div', { className: lead.location_verified ? 'text-xs text-emerald-600' : 'text-xs text-slate-400' }, lead.location_verified ? 'Location verified' : 'Location unverified')),
      el('td', {}, el('div', {}, `${lead.search_location}, ${lead.search_district}`), el('div', { className: 'text-xs text-slate-500' }, lead.service)),
      el('td', { className: 'whitespace-nowrap' }, lead.rating === null ? '—' : el('div', {}, el('span', { className: 'text-amber-500' }, '★ '), `${lead.rating} (${lead.review_count ?? '?'})`)),
      el('td', {}, tag(lead.service_relevance)), el('td', {}, tag(lead.verification_status)),
      el('td', {}, tag(lead.onboarding_status)), el('td', {}, tag(lead.contact_priority)),
      el('td', { className: 'whitespace-nowrap' }, lead.last_contacted_on || '—'),
      el('td', {}, el('button', { type: 'button', className: 'btn btn-secondary btn-small', onclick: () => openManage(lead) }, 'Manage')))));
    if (!data.items.length) $('leads').append(el('tr', {}, el('td', { colSpan: 12, className: 'empty' }, 'No providers match these filters.')));
  } catch (error) { if (mine === latest) showServerError(error.message); }
}

async function locations() {
  const district = form.district_id.value;
  const rows = await api('/locations' + (district ? '?district_id=' + district : ''));
  options(form.search_location_id, rows, 'name', true);
}

form.addEventListener('submit', event => event.preventDefault());
form.addEventListener('input', event => {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    page = 1;
    if (event.target.name === 'district_id') await locations().catch(error => showServerError(error.message));
    load();
  }, event.target.name === 'q' ? 300 : 0);
});
function clearField(name) {
  const field = form.elements[name];
  if (field instanceof RadioNodeList) [...field].find(radio => radio.value === '').checked = true; // "All"
  else field.value = '';
}

function clearFilters() {
  for (const name of [...FIELDS.map(field => field.name), 'q']) clearField(name);
  locations().catch(error => showServerError(error.message));
  page = 1;
  load();
}
$('filter-clear').addEventListener('click', clearFilters);
$('filter-toggle').addEventListener('click', () => setPanel($('filter-panel').hidden));
$('filter-close').addEventListener('click', () => { setPanel(false); $('filter-toggle').focus(); });
document.addEventListener('keydown', event => { if (event.key === 'Escape' && !$('filter-panel').hidden) { setPanel(false); $('filter-toggle').focus(); } });
document.addEventListener('click', event => { if (!$('filter-panel').hidden && !event.target.closest('#filters .relative')) setPanel(false); });
document.querySelectorAll('.sort').forEach(button => button.addEventListener('click', () => {
  order = sort === button.dataset.sort && order === 'asc' ? 'desc' : 'asc';
  sort = button.dataset.sort;
  page = 1;
  load();
}));

function openManage(lead) {
  editing = lead;
  $('manage-title').textContent = lead.business_name;
  $('manage-sub').textContent = [lead.business_address, ...(lead.phones.length ? lead.phones : [])].filter(Boolean).join(' · ') || 'No address or phone captured';
  for (const name of ['service_relevance', 'verification_status', 'onboarding_status', 'contact_priority'])
    manageForm[name].value = lead[name];
  manageForm.last_contacted_on.value = lead.last_contacted_on || '';
  manageForm.last_contacted_on.max = new Date().toLocaleDateString('en-CA');
  manageForm.notes.value = lead.notes || '';
  $('manage-error').hidden = true;
  const box = $('duplicates');
  box.replaceChildren(el('p', { className: 'text-slate-400' }, lead.possible_duplicate ? 'Loading…' : 'None found.'));
  dialog.showModal();
  if (lead.possible_duplicate) api(`/leads/${lead.id}/duplicates`).then(data => {
    if (editing !== lead) return;
    box.replaceChildren(...data.items.map(match => el('div', { className: 'rounded-lg border border-slate-200 p-3' },
      el('div', { className: 'font-medium text-indigo-700' }, link(match.maps_url, match.business_name) || match.business_name),
      el('div', { className: 'text-xs text-slate-500' }, match.business_address || 'No address'),
      el('div', { className: 'text-xs text-slate-500' }, match.phones.join(', ') || 'No phone'),
      el('div', { className: 'mt-1 flex flex-wrap gap-1.5' }, ...match.reasons.map(reason => el('span', { className: 'badge badge-amber' }, reason))))));
    if (!data.items.length) box.textContent = 'None found.';
  }).catch(error => { box.textContent = error.message; });
}

manageForm.addEventListener('submit', async event => {
  event.preventDefault();
  const fields = ['service_relevance', 'verification_status', 'onboarding_status', 'contact_priority'];
  const payload = Object.fromEntries(fields.map(name => [name, manageForm[name].value]));
  payload.last_contacted_on = manageForm.last_contacted_on.value || null;
  payload.notes = manageForm.notes.value.trim() || null;
  try {
    await api(`/leads/${editing.id}`, { method: 'PATCH', body: payload });
    dialog.close();
    await Promise.all([load(), summary()]);
  } catch (error) { $('manage-error').textContent = error.message; $('manage-error').hidden = false; }
});
$('manage-cancel').addEventListener('click', () => dialog.close());
$('previous').addEventListener('click', () => { page--; load(); });
$('next').addEventListener('click', () => { page++; load(); });

buildFilters();
openGroup(GROUPS[0]); // Starts with the first category open.

(async () => {
  try {
    const [districts, services] = await Promise.all([api('/districts'), api('/services')]);
    options(form.district_id, districts, 'name', true);
    options(form.service_id, services, 'name', true);
    await locations();
  } catch (error) { showServerError(error.message); }
  load();
  summary().catch(error => showServerError(error.message));
})();
