'use strict';
const NUMBERS = [['total_collected', 'Total collected'], ['unique_businesses', 'Unique businesses'], ['with_phone', 'With phone'], ['with_website', 'With website']];
const STATUSES = ['completed', 'capturing', 'paused', 'pending'];
const tile = (value, label) => el('div', { className: 'stat' },
  el('div', { className: 'stat-value' }, String(value)), el('div', { className: 'stat-label' }, label));
const small = (value, label) => el('div', { className: 'rounded-lg bg-slate-50 p-3' },
  el('div', { className: 'text-xl font-semibold tabular-nums' }, String(value)), el('div', { className: 'text-xs text-slate-500' }, label));

function campaignCard(title, stats, locations) {
  const done = locations.filter(location => location.status === 'completed').length;
  const groups = STATUSES.map(status => {
    const names = locations.filter(location => location.status === status);
    return el('details', { className: 'rounded-lg border border-slate-200 px-3 py-2' },
      el('summary', { className: 'cursor-pointer text-sm' }, badge(status, String(names.length)), ` ${status} locations`),
      el('div', { className: 'mt-2 flex max-h-40 flex-wrap gap-1.5 overflow-y-auto' },
        ...(names.length ? names.map(location => el('span', { className: 'rounded-md bg-slate-100 px-2 py-1 text-xs' }, location.name))
          : [el('span', { className: 'text-xs text-slate-400' }, 'None')])));
  });
  return el('section', { className: 'card space-y-4 p-5' },
    el('h2', { className: 'font-semibold' }, title),
    el('div', {},
      el('div', { className: 'mb-1 flex justify-between text-xs text-slate-500' }, el('span', {}, 'Locations completed'), el('span', {}, `${done} of ${locations.length}`)),
      el('progress', { className: 'meter', max: locations.length || 1, value: done, ariaLabel: 'Locations completed' })),
    el('div', { className: 'grid grid-cols-2 gap-2 sm:grid-cols-4' }, ...NUMBERS.map(([key, label]) => small(stats[key], label))),
    el('div', { className: 'grid gap-2 sm:grid-cols-2' }, ...groups));
}

(async () => {
  try {
    const [stats, districts, services] = await Promise.all([api('/stats'), api('/districts'), api('/services')]);
    $('overall').replaceChildren(...NUMBERS.map(([key, label]) => tile(stats.overall[key], label)));
    const cards = stats.campaigns.map(c => campaignCard(`${c.district} + ${c.service}`, c, c.location_status));
    // Combinations nobody has captured yet: every active location is pending.
    const started = new Set(stats.campaigns.map(c => `${c.district}|${c.service}`));
    const empty = Object.fromEntries(NUMBERS.map(([key]) => [key, 0]));
    for (const district of districts.filter(d => d.active)) {
      const missing = services.filter(s => s.active && !started.has(`${district.name}|${s.name}`));
      if (!missing.length) continue;
      const locations = (await api('/locations?district_id=' + district.id)).filter(l => l.active).map(l => ({ ...l, status: 'pending' }));
      cards.push(...missing.map(service => campaignCard(`${district.name} + ${service.name} (not started)`, empty, locations)));
    }
    $('campaigns').replaceChildren(...cards);
  } catch (error) { showServerError(error.message); }
})();
