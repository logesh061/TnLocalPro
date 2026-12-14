'use strict';
const $ = id => document.getElementById(id);

// Scraped text is untrusted: it is only ever added as text, never as HTML.
function el(tag, attributes = {}, ...children) {
  const node = Object.assign(document.createElement(tag), attributes);
  node.append(...children.filter(child => child !== null && child !== undefined && child !== false));
  return node;
}

function link(href, text) {
  return /^https?:\/\//i.test(href || '') ? el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, text) : null;
}

async function api(path, { method = 'GET', body } = {}) {
  let response;
  try {
    response = await fetch('/api/v1' + path, {
      method, headers: { 'X-TnScrap-Client': 'dashboard', ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body && JSON.stringify(body),
    });
  } catch {
    showServerError('The TnLocalPro server is not reachable. Start it with "python3 -m backend.app".');
    throw new Error('The TnLocalPro server is not reachable.');
  }
  $('server-error').hidden = true;
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) throw new Error(result?.detail || `Server error (${response.status}).`);
  return result;
}

function showServerError(text) {
  $('server-error').textContent = text;
  $('server-error').hidden = false;
}

const BADGES = {
  completed: 'badge badge-green', capturing: 'badge badge-blue', paused: 'badge badge-amber', pending: 'badge badge-grey',
  New: 'badge badge-blue', Verified: 'badge badge-violet', Qualified: 'badge badge-green', Rejected: 'badge badge-red',
};
const badge = (value, text = value) => el('span', { className: BADGES[value] || 'badge badge-amber' }, text);

function options(select, rows, label, all) {
  const previous = select.value;
  select.replaceChildren(...(all ? [new Option('All', '')] : []), ...rows.map(row => new Option(row[label], row.id)));
  if ([...select.options].some(option => option.value === previous)) select.value = previous;
}
