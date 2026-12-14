// Tests against the REAL samples (local only). Expected values were read from the HTML
// with a separate tool (BeautifulSoup), not produced by the parser under test.
const test = require('node:test');
const assert = require('node:assert');
const { extract, available } = require('./extract.js');

// name, phone, rating, reviews, category, card address, website host
const EXPECTED = [
  ['Ragu Water Leakage Services', '063807 82881', 4.6, 65, 'Painting', 'opposite Lathangi School', null], // sponsored: ad redirect only
  ['Smart Home Finishing', '086107 34516', 4.7, 36, 'Painter', '04, (Basement, Malarvizhi Complex, Dr Rajendra Prasad Rd', null],
  ['Aadhis Painting Contractors', '076394 48880', 5, 1, 'Painting', 'Shop No.16, 7th Street Ext', 'coimbatorecityads.com'],
  ['Tamilnadu Painters', '081480 01555', 4.9, 188, 'Painting', '4/1, Sabari Nagar, Water Tank, opp. Udayampalayam', 'tamilnadupainters.com'],
  ['Ads Professional Painting & Designing Engineers', '095666 13732', 4.8, 30, 'Contractor', '7th Street Ext', null],
  ['Dott Design - Painting works in coimbatore', '098949 44622', 5, 65, 'Painter', '103', 'dottdesigns.com'],
  ['SREE MAHADEV PAINTING CONTACTOR', '098420 27009', 4.9, 77, 'Contractor', 'Amma kulam, 58C LML COLONY, 3rd Street, Road', 'immanuelpaintingcontractor.in'],
  ['Asian Paints Beautiful Homes Painting Service', '08071 681 538', 5, 42, 'Painter', 'Gaamdhenu Hardwares, Vilankuruchi Main Rd', 'www.asianpaints.com'],
  ['Painting Contractors in Coimbatore - Design Brandable and Associates', '098433 86568', 4.9, 229, 'Painting', 'Sri Maruthachala, 58', 'designbrandableandassociates.in'],
  ['Udhayam Buildcare', '099625 56653', 5, 102, 'Waterproofing service', '180, Dr Radhakrishna St', 'udhayambuildcare.com'],
];
const row = r => [r.business_name, r.phone_raw, r.rating, r.review_count, r.category, r.address,
  r.website && new URL(r.website).hostname];

test('real Coimbatore samples', { skip: available ? false : 'samples or Chrome not available' }, async t => {
  const data = extract();
  await t.test('results list fields', () => assert.deepStrictEqual(data.results.map(row), EXPECTED));
  await t.test('identifiers and coordinates', () => {
    for (const r of data.results) {
      assert.match(r.place_id, /^ChIJ[\w-]+$/);
      assert.match(r.feature_id, /^0x[0-9a-f]+:0x[0-9a-f]+$/);
      assert.ok(r.latitude > 10 && r.latitude < 12 && r.longitude > 76 && r.longitude < 78);
    }
    for (const key of ['place_id', 'feature_id']) assert.strictEqual(new Set(data.results.map(r => r[key])).size, 10);
    assert.deepStrictEqual([data.results[2].latitude, data.results[2].longitude], [11.0220574, 76.9659545]);
  });
  await t.test('business profile is read from its own panel only', () => {
    assert.deepStrictEqual(row(data.profile), ['Aadhis Painting Contractors', '076394 48880', 5, 1, 'Painting',
      'Shop No.16, 7th Street Ext, 7th St Extension, Gandhipuram, Coimbatore, Tamil Nadu 641012', 'coimbatorecityads.com']);
    assert.deepStrictEqual(data.profile.phones, []);
    assert.strictEqual(data.profile.place_id, 'ChIJodz2TuJZqDsRMK_MeMqzGuQ');
    assert.strictEqual(data.businessList.length, 10);
  });
  await t.test('sponsored detection', () => {
    assert.deepStrictEqual(data.results.map(r => r.is_sponsored), [true, ...Array(9).fill(false)]);
    assert.strictEqual(data.results[0].website, null);
    assert.strictEqual(data.profile.is_sponsored, null);
  });
  await t.test('URL without Place ID or pin falls back by feature ID only', () => {
    assert.strictEqual(data.featureOnly.place_id, 'ChIJodz2TuJZqDsRMK_MeMqzGuQ');
    assert.strictEqual(data.featureOnly.latitude, 11.0220574);
  });
  await t.test('URL with no identifiers leaves them empty', () => {
    for (const key of ['place_id', 'feature_id', 'latitude', 'longitude']) assert.strictEqual(data.bare[key], null, key);
    assert.strictEqual(data.bare.phone_raw, '076394 48880');
  });
  const need = { skip: data.live ? false : 'samples/urls.txt not provided' };
  await t.test('real address-bar URL: Feature ID', need, () =>
    assert.strictEqual(data.live.featureId, '0x3ba859e24ef6dca1:0xe41ab3ca78ccaf30'));
  await t.test('real address-bar URL: carries no Place ID', need, () => {
    assert.ok(!data.live.url.includes('!19s'));
    assert.strictEqual(data.live.placeId, null);
  });
  await t.test('real address-bar URL: pin coordinates, not the viewport', need, () => {
    assert.match(data.live.url, /\/@11\.1841103,76\.8808855,11z\//);
    assert.deepStrictEqual(data.live.coordinates, { latitude: 11.0220574, longitude: 76.9659545 });
  });
  await t.test('real address-bar URL: profile, Place ID from the same-Feature-ID list link', need, () => {
    assert.strictEqual(data.live.profile.business_name, 'Aadhis Painting Contractors');
    assert.strictEqual(data.live.profile.place_id, 'ChIJodz2TuJZqDsRMK_MeMqzGuQ');
  });
  await t.test('real address-bar URL without a list: Place ID stays unavailable', need, () => {
    const p = data.live.withoutList;
    assert.strictEqual(p.place_id, null);
    assert.deepStrictEqual([p.feature_id, p.latitude, p.longitude, p.phone_raw],
      ['0x3ba859e24ef6dca1:0xe41ab3ca78ccaf30', 11.0220574, 76.9659545, '076394 48880']);
  });
  await t.test('no profile for a mismatched or search URL', () => {
    assert.strictEqual(data.stale, null);
    assert.strictEqual(data.searchPage, null);
  });
});
