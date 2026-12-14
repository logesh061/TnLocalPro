// Observes what you browse on a paired Maps tab. Never clicks, scrolls or submits.
(async () => {
  'use strict';
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const alive = () => { try { return !!chrome.runtime?.id; } catch { return false; } };
  let pairing = null;
  for (let attempt = 0; attempt < 10 && !pairing && alive(); attempt++) {
    pairing = (await chrome.runtime.sendMessage({ type: 'PAIRING' }).catch(() => null))?.result ?? null;
    if (!pairing) await sleep(300);
  }
  if (!pairing) return;

  // A business page keeps whatever the last results URL was: after you search for
  // something else, listings opened from it are not captured.
  let searchMatches = null;
  function matching() {
    if (location.pathname.startsWith('/maps/search/')) {
      searchMatches = TnMaps.matchesSearch(location.href, pairing.search_query);
    } else if (searchMatches === null) {
      // Loaded straight onto a place: only a single-result search, with no list.
      searchMatches = location.pathname.startsWith('/maps/place/') && !document.querySelector('div[role="feed"]');
    }
    return searchMatches;
  }

  // The panel can lag behind the address bar, so keep a profile only once it is unchanged.
  let lastProfile = null;
  function observe() {
    if (!matching()) { lastProfile = null; return { records: [], again: false }; }
    const records = TnMaps.scan(document);
    const profile = TnMaps.profile(document, location.href);
    const seen = profile && JSON.stringify(profile);
    const stable = seen && seen === lastProfile;
    lastProfile = seen;
    if (stable) records.push(profile);
    return { records, again: !!seen && !stable };
  }

  const sent = new Set();
  let timer = null, busy = false, dirty = false, warned = false, watcher = null;
  function schedule(delay = 500) { timer ??= setTimeout(run, delay); }
  async function run() {
    timer = null;
    if (!alive()) return watcher.disconnect();
    if (busy) { dirty = true; return; }
    busy = true;
    const { records, again } = observe();
    const fresh = records.map(record => [JSON.stringify(record), record]).filter(([signature]) => !sent.has(signature));
    const warning = searchMatches ? (document.querySelector('div[role="feed"], h1.DUwDvf') ? null : 'No results list or business panel detected on this page.')
      : 'This Maps search differs from the capture, so nothing is being saved.';
    if (fresh.length || !!warning !== warned) {
      const reply = await chrome.runtime.sendMessage({
        type: 'OBSERVE', capture_id: pairing.id, records: fresh.map(([, record]) => record), warning,
      }).catch(() => null);
      if (reply?.ok && reply.result?.active) {
        warned = !!warning;
        for (const [signature] of fresh) sent.add(signature);
      }
    }
    busy = false;
    if (dirty || again) { dirty = false; schedule(1000); }
  }

  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id || message.type !== 'SNAPSHOT' || message.capture_id !== pairing.id) return;
    reply({ capture_id: pairing.id, records: observe().records });
  });
  watcher = new MutationObserver(() => schedule());
  watcher.observe(document.body, { childList: true, subtree: true, characterData: true });
  window.addEventListener('pagehide', () => { clearTimeout(timer); timer = null; run(); });
  schedule(0);
})();
