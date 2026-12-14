// All inputs here are hand-written strings. Real-sample tests are in samples.test.js.
const test = require('node:test');
const assert = require('node:assert');
const M = require('../../extension/maps-parser.js');

test('Indian mobile, landline and toll-free formats', () => {
  for (const number of ['+91 98765 43210', '98765 43210', '098765 43210', '+91-9876543210', '9876543210',
    '0422 223 4567', '0421-2201234', '+91 422 2234567', '04259 222333', '(0422) 2234567',
    '1800 123 4567', '1800-425-1234', '18001234567']) {
    assert.deepStrictEqual(M.phones(`Painter · ${number} · Open`), [number], number);
  }
});

test('original display text is preserved', () => {
  assert.deepStrictEqual(M.phones('Call +91 98765–43210'), ['+91 98765–43210']);
});

test('multiple numbers, repeats removed', () => {
  assert.deepStrictEqual(M.phones('98765 43210 / 0422 223 4567, +91 98765 43210'), ['98765 43210', '0422 223 4567']);
  assert.deepStrictEqual(M.phones('9876543210/9443012345'), ['9876543210', '9443012345']);
});

test('unrelated numbers are not phones', () => {
  for (const value of ['4.5(1,234)', '4.8 stars 12,34,567 Reviews', '641012', 'Coimbatore 641 012',
    '12/4 Gandhi Nagar', 'Opens 9:00 am - 8:30 pm', '15 years in business', '₹1,50,000', '12345 67890',
    '11.0168445, 76.9558321', '4.9876543210', '1234567890', '', null]) {
    assert.deepStrictEqual(M.phones(value), [], String(value));
  }
});

const PLACE = 'https://www.google.com/maps/place/Sri+Murugan+Painters/data=!4m7!3m6!1s0x3ba859af2f971cb5:0x2fc1c81e183ed282!8m2!3d11.0168445!4d76.9558321!16s%2Fg%2F11abc!19sChIJtRyXL69ZqDsRgtI-GB7IwS8?hl=en';

test('place ID and feature ID stay separate', () => {
  assert.strictEqual(M.placeId(PLACE), 'ChIJtRyXL69ZqDsRgtI-GB7IwS8');
  assert.strictEqual(M.featureId(PLACE), '0x3ba859af2f971cb5:0x2fc1c81e183ed282');
  const only = 'https://www.google.com/maps/place/X/data=!1s0x1a:0x2b';
  assert.strictEqual(M.placeId(only), null);
  assert.strictEqual(M.featureId(only), '0x1a:0x2b');
  assert.strictEqual(M.placeId('https://www.google.com/maps/search/?api=1&query_place_id=ChIJabcdefgh12'), 'ChIJabcdefgh12');
});

test('coordinates come from the pin only', () => {
  assert.deepStrictEqual(M.coordinates(PLACE), { latitude: 11.0168445, longitude: 76.9558321 });
  const none = { latitude: null, longitude: null };
  for (const url of [
    'https://www.google.com/maps/search/painters/@11.01,76.95,15z',
    'https://www.google.com/maps/place/X/@11.01,76.95,15z',
    'https://www.google.com/maps/place/X/data=!3d91.5!4d76.9',
    'https://www.google.com/maps/place/X/data=!3d11.0!4d181',
    'https://www.google.com/maps/place/X/data=!3d11!4d76!3d12!4d77',
    'not a url at all',
  ]) assert.deepStrictEqual(M.coordinates(url), none, url);
});

test('Maps URLs and decoding', () => {
  assert.strictEqual(M.mapsUrl('https://google.co.in/maps/place/x?entry=ttu#a'), 'https://www.google.co.in/maps/place/x');
  assert.strictEqual(M.mapsUrl('https://www.google.com.evil.example/maps/place/x'), null);
  assert.strictEqual(M.mapsUrl('https://www.google.com/search?q=maps'), null);
  assert.strictEqual(M.mapsUrl(''), null);
  assert.strictEqual(M.nameFromUrl('https://www.google.com/maps/place/A+%26+B+%E0%AE%AA/@1,2'), 'A & B ப');
  assert.strictEqual(M.nameFromUrl('https://www.google.com/maps/place/100%+Paints'), '100% Paints');
});

test('search matching uses the stored query', () => {
  const query = 'Painters in Pollachi, Coimbatore District, Tamil Nadu, India';
  const url = `https://www.google.com/maps/search/${encodeURIComponent(query)}/@10.6,77.0,13z`;
  assert.ok(M.matchesSearch(url, query));
  assert.ok(M.matchesSearch(url.replace(/%20/g, '+').replace('google.com', 'google.co.in'), query));
  assert.ok(!M.matchesSearch(url, query.replace('Painters', 'Plumbers')));
  assert.ok(!M.matchesSearch(url, ''));
});

test('website, address, rating and review text', () => {
  assert.strictEqual(M.website('/url?q=https%3A%2F%2Fexample.in%2F&sa=U'), 'https://example.in/');
  for (const bad of ['/aclk?sa=l&ai=x', 'https://www.googleadservices.com/pagead/aclk?x=1', '/url?q=https%3A%2F%2Fad.doubleclick.net%2Fc', undefined, '', 'javascript:alert(1)', 'https://maps.google.co.in/x']) assert.strictEqual(M.website(bad), null);
  for (const value of ['12, Avinashi Road, Coimbatore', 'No. 5, Cross Cut Road, Gandhipuram', '12/4 Gandhi Nagar, Tiruppur', '4/14, Maruthi Nivas, Peelamedu']) {
    assert.strictEqual(M.address(`Address: ${value} `), value);
  }
  assert.strictEqual(M.address(undefined), null);
  assert.strictEqual(M.rating('4.5 stars 1,234 Reviews'), 4.5);
  assert.strictEqual(M.rating('12 reviews'), null);
  assert.strictEqual(M.reviewCount('(1,23,456)'), 123456);
  assert.strictEqual(M.reviewCount('4.5 stars 87 Reviews'), 87);
  assert.strictEqual(M.reviewCount('4.5 stars'), null);
});
