// Draft logic without Chrome APIs: merging, batching and acknowledgement.
// A draft record is only ever removed when the user discards the whole draft.
(function (root) {
  'use strict';
  const BATCH = 50;
  const PIN = /(?<!\d)[1-9]\d{2} ?\d{3}(?!\d)/;
  const empty = value => value === null || value === undefined || value === '' || (Array.isArray(value) && !value.length);
  const letters = value => value.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, '');

  // Feature ID first: a business page may have no Place ID, but shares the card's Feature ID.
  const key = record => record.feature_id ? 'feature:' + record.feature_id
    : record.place_id ? 'place:' + record.place_id : 'url:' + record.maps_url;

  const signature = record => JSON.stringify(Object.keys(record).sort().map(name => [name, record[name]]));

  // Same rule as the server: a street fragment from a card never replaces a full address.
  function fuller(old, value) {
    if (!old) return true;
    if (PIN.test(old)) return PIN.test(value) && letters(value).length > letters(old).length;
    return PIN.test(value) || (letters(value).length > letters(old).length && letters(value).includes(letters(old)));
  }

  function combine(old, incoming) {
    const result = { ...old };
    for (const [name, value] of Object.entries(incoming)) {
      if (empty(value)) { if (!(name in result)) result[name] = value; continue; }
      if (name === 'maps_url' && result.maps_url) continue;
      if (name === 'address' && !fuller(result.address, value)) continue;
      if (name === 'is_sponsored') { result.is_sponsored = result.is_sponsored === true || value; continue; }
      result[name] = value;
    }
    const numbers = [...new Set([old.phone_raw, ...(old.phones || []), incoming.phone_raw, ...(incoming.phones || [])].filter(Boolean))];
    if (numbers.length) { result.phone_raw = numbers[0]; result.phones = numbers.slice(1, 6); }
    return result;
  }

  function create(session, now = Date.now()) {
    const { id, token, maps_url, search_query, search_location, district, service } = session;
    return {
      id, token, maps_url, search_query, search_location, district, service,
      status: 'capturing', records: {}, acked: {}, rejected: {}, queue: [],
      last_error: null, warning: null, created_at: now, updated_at: now,
    };
  }

  function merge(draft, records) {
    for (const record of records) {
      if (!record?.business_name || !record.maps_url) continue;
      const id = key(record);
      draft.records[id] = combine(draft.records[id] || {}, record);
    }
  }

  const unsent = draft => Object.entries(draft.records).filter(([id, record]) => {
    const now = signature(record);
    return draft.acked[id] !== now && draft.rejected[id]?.signature !== now;
  });

  // The queued batch is immutable until acknowledged, so a retry repeats the same key
  // and payload and the server cannot store it twice.
  function nextBatch(draft, uuid) {
    if (draft.queue.length) return draft.queue[0];
    const waiting = unsent(draft).slice(0, BATCH);
    if (!waiting.length) return null;
    const batch = { idempotency_key: uuid(), records: waiting.map(([, record]) => structuredClone(record)) };
    draft.queue.push(batch);
    return batch;
  }

  function acknowledge(draft, batch, receipt) {
    const accepted = receipt?.accepted, rejected = receipt?.rejected;
    if (!Array.isArray(accepted) || !Array.isArray(rejected) || accepted.length + rejected.length !== batch.records.length) {
      throw new Error('The server sent an incomplete receipt. Your draft is kept.');
    }
    for (const { index } of accepted) {
      const record = batch.records[index];
      draft.acked[key(record)] = signature(record);
      delete draft.rejected[key(record)];
    }
    for (const { index, error } of rejected) {
      const record = batch.records[index];
      draft.rejected[key(record)] = { signature: signature(record), error };
    }
    draft.queue = draft.queue.filter(item => item.idempotency_key !== batch.idempotency_key);
  }

  function stats(draft) {
    const entries = Object.entries(draft.records);
    return {
      total: entries.length,
      withPhone: entries.filter(([, record]) => record.phone_raw).length,
      sponsored: entries.filter(([, record]) => record.is_sponsored === true).length,
      saved: entries.filter(([id, record]) => draft.acked[id] === signature(record)).length,
      pending: unsent(draft).length,
      rejected: entries.filter(([id, record]) => draft.rejected[id]?.signature === signature(record)).length,
    };
  }

  const api = { key, signature, create, combine, merge, nextBatch, acknowledge, stats };
  root.TnDrafts = api;
  if (typeof module !== 'undefined') module.exports = api;
})(globalThis);
