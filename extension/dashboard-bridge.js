// Relays a fixed set of requests from the local dashboard page to the service worker.
// It cannot submit, complete or discard, and no capture token or record is returned.
(() => {
  'use strict';
  // Match patterns ignore ports, so the exact origin is checked here and in the worker.
  if (location.origin !== 'http://127.0.0.1:8765' || location.pathname !== '/') return;
  const ACTIONS = ['PING', 'START', 'RESUME', 'CAPTURES', 'REQUEST_STATUS'];
  window.addEventListener('message', async event => {
    const data = event.data;
    if (event.source !== window || event.origin !== location.origin || data?.source !== 'tnscrap-dashboard' || !ACTIONS.includes(data.action)) return;
    let answer;
    try {
      answer = await chrome.runtime.sendMessage({
        type: 'DASHBOARD', action: data.action, requestId: data.requestId, captureId: data.captureId,
        location_id: data.location_id, search_phrase_id: data.search_phrase_id,
      });
    } catch { answer = { ok: false, code: 'RELOAD' }; }
    window.postMessage({ ...answer, source: 'tnscrap-extension', messageId: data.messageId }, location.origin);
  });
})();
