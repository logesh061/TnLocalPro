'use strict';
const KINDS = {
  locations: { field: 'name', parent: 'district_id', select: 'district' },
  services: { field: 'name' },
  'search-phrases': { field: 'phrase', parent: 'service_id', select: 'service' },
};

function message(text) {
  $('message').textContent = text || '';
  $('message').hidden = !text;
}

async function change(path, options_, reload) {
  message('');
  try { await api(path, options_); }
  catch (error) { message(error.message); return false; }
  await reload();
  return true;
}

async function list(kind) {
  const { field, parent, select } = KINDS[kind];
  if (parent && !$(select).value) return $(kind).replaceChildren();
  const rows = await api(`/${kind}` + (parent ? `?${parent}=${$(select).value}` : ''));
  const reload = kind === 'services' ? loadAll : () => list(kind);
  $(kind).replaceChildren(...rows.map(row => {
    const input = el('input', { className: row.active ? 'field' : 'field !bg-slate-100 !text-slate-400 line-through', value: row[field], ariaLabel: row[field] });
    const save = () => change(`/${kind}/${row.id}`, { method: 'PATCH', body: { [field]: input.value } }, reload);
    input.addEventListener('keydown', event => { if (event.key === 'Enter') save(); });
    return el('li', { className: 'flex items-center gap-1.5' }, input,
      el('button', { className: 'btn btn-secondary btn-small', onclick: save }, 'Save'),
      el('button', { className: 'btn btn-secondary btn-small w-24', onclick: () => change(`/${kind}/${row.id}`, { method: 'PATCH', body: { active: !row.active } }, reload) },
        row.active ? 'Deactivate' : 'Activate'));
  }));
}

async function loadAll() {
  try {
    const [districts, services] = await Promise.all([api('/districts'), api('/services')]);
    options($('district'), districts, 'name');
    options($('service'), services, 'name');
    await Promise.all(Object.keys(KINDS).map(list));
  } catch (error) { message(error.message); }
}

for (const form of document.querySelectorAll('form[data-kind]')) {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const kind = form.dataset.kind, { field, parent, select } = KINDS[kind];
    const input = form.querySelector('input');
    const body = { [field]: input.value, ...(parent ? { [parent]: Number($(select).value) } : {}) };
    if (await change('/' + kind, { method: 'POST', body }, kind === 'services' ? loadAll : () => list(kind))) input.value = '';
  });
}
$('district').addEventListener('change', () => list('locations').catch(error => message(error.message)));
$('service').addEventListener('change', () => list('search-phrases').catch(error => message(error.message)));
loadAll();
