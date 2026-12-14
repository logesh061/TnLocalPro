// The only network access in the extension: the local TnLocalPro server.
(function (root) {
  'use strict';
  const BASE = 'http://127.0.0.1:8765/api/v1';

  class ApiError extends Error {
    // status 0: the server could not be reached, so the outcome is unknown.
    constructor(message, status) { super(message); this.status = status; }
  }

  async function request(path, { method = 'GET', body, token } = {}) {
    let response;
    try {
      response = await fetch(BASE + path, {
        method, credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(15000),
        headers: {
          'X-TnScrap-Client': 'extension',
          ...(body ? { 'Content-Type': 'application/json' } : {}),
          ...(token ? { Authorization: 'Bearer ' + token } : {}),
        },
        body: body && JSON.stringify(body),
      });
    } catch {
      throw new ApiError('The local TnLocalPro server is not reachable. Start it with "python3 -m backend.app". Your draft is kept.', 0);
    }
    const result = await response.json().catch(() => null);
    if (!response.ok || result === null) {
      throw new ApiError(result?.detail || `Server error (${response.status}). Your draft is kept.`, response.status);
    }
    return result;
  }

  root.TnApi = { request, ApiError };
})(globalThis);
