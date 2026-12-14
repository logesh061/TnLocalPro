const test = require('node:test');
const assert = require('node:assert');
const D = require('../../extension/drafts.js');

const url = 'https://www.google.com/maps/place/a';
const card = { business_name: 'A', maps_url: url, feature_id: '0x1:0x2', place_id: 'ChIJabc', address: '7th Street Ext',
  phone_raw: '98765 43210', phones: [], is_sponsored: true };
const page = { business_name: 'A', maps_url: url + '?x', feature_id: '0x1:0x2', place_id: null,
  address: 'Shop 16, 7th Street Ext, Coimbatore 641012', phone_raw: '0422 223 4567', is_sponsored: null };
const fresh = () => D.create({ id: 's', token: 't' }, 1);
const ids = () => { let n = 0; return () => 'key-0000' + ++n; };
const ok = batch => ({ accepted: batch.records.map((_, index) => ({ index })), rejected: [] });

test('card and page merge in either order without losing anything', () => {
  for (const order of [[card, page], [page, card]]) {
    const draft = fresh();
    D.merge(draft, order);
    const [record, ...rest] = Object.values(draft.records);
    assert.strictEqual(rest.length, 0);
    assert.strictEqual(record.address, page.address);
    assert.strictEqual(record.place_id, 'ChIJabc');
    assert.strictEqual(record.is_sponsored, true);
    assert.deepStrictEqual([record.phone_raw, ...record.phones].sort(), ['0422 223 4567', '98765 43210']);
  }
});

test('unacknowledged batch is retried unchanged', () => {
  const draft = fresh(), uuid = ids();
  D.merge(draft, [card]);
  const first = D.nextBatch(draft, uuid);
  D.merge(draft, [{ ...card, rating: 4 }]);
  assert.strictEqual(D.nextBatch(draft, uuid), first);
  assert.strictEqual(first.records[0].rating, undefined);
  D.acknowledge(draft, first, ok(first));
  assert.strictEqual(D.stats(draft).pending, 1); // changed since it was sent
  assert.strictEqual(D.nextBatch(draft, uuid).idempotency_key, 'key-00002');
});

test('batches of 50; rejected records are kept and do not block', () => {
  const draft = fresh(), uuid = ids();
  D.merge(draft, Array.from({ length: 51 }, (_, i) => ({ ...card, feature_id: 'f' + i })));
  const batch = D.nextBatch(draft, uuid);
  assert.strictEqual(batch.records.length, 50);
  const receipt = ok(batch);
  receipt.accepted.shift();
  receipt.rejected = [{ index: 0, error: 'bad' }];
  D.acknowledge(draft, batch, receipt);
  const second = D.nextBatch(draft, uuid);
  assert.strictEqual(second.records.length, 1);
  D.acknowledge(draft, second, ok(second));
  assert.strictEqual(D.nextBatch(draft, uuid), null);
  assert.deepStrictEqual([D.stats(draft).total, D.stats(draft).saved, D.stats(draft).rejected], [51, 50, 1]);
});

test('an incomplete receipt acknowledges nothing', () => {
  const draft = fresh();
  D.merge(draft, [card]);
  const batch = D.nextBatch(draft, ids());
  for (const receipt of [{}, null, { accepted: [], rejected: [] }]) {
    assert.throws(() => D.acknowledge(draft, batch, receipt));
  }
  assert.strictEqual(draft.queue.length, 1);
});
