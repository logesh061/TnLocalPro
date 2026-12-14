'use strict';
// Page side of the extension bridge. A missing answer is reported, never ignored.
const bridge = (() => {
  const waiting = new Map();
  window.addEventListener('message', event => {
    if (event.source !== window || event.origin !== location.origin || event.data?.source !== 'tnscrap-extension') return;
    waiting.get(event.data.messageId)?.(event.data);
  });
  return function send(action, details = {}, timeout = 3000) {
    const messageId = crypto.randomUUID();
    return new Promise(resolve => {
      const finish = answer => { clearTimeout(timer); waiting.delete(messageId); resolve(answer); };
      const timer = setTimeout(() => finish({ ok: false, code: 'NO_ANSWER' }), timeout);
      waiting.set(messageId, finish);
      window.postMessage({ source: 'tnscrap-dashboard', messageId, action, ...details }, location.origin);
    });
  };
})();
