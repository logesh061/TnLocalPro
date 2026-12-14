// Hand-written stand-ins for a card's queried elements. They are NOT Maps markup: no real
// unrated listing has been sampled. They cover only how the row texts are interpreted.
const test = require('node:test');
const assert = require('node:assert');
const M = require('../../extension/maps-parser.js');

function card({ rows, rating, reviews }) {
  const element = value => value === undefined ? null : { textContent: value };
  const found = {
    'a.hfpxzc, a[href*="/maps/place/"]': { getAttribute: () => 'https://www.google.com/maps/place/A/data=!1s0x1:0x2' },
    '.qBF1Pd': element('A'), '.MW4etd': element(rating), '.UY7F9': element(reviews),
  };
  return M.card({
    querySelector: selector => found[selector] ?? null,
    querySelectorAll: () => rows.map(value => ({ textContent: value, querySelector: () => null })),
  });
}
const pick = r => [r.category, r.address, r.rating, r.review_count];

test('listing with a rating and review count', () => {
  assert.deepStrictEqual(pick(card({ rows: ['Painter · 12, Avinashi Road'], rating: '4.5', reviews: '(1,234)' })),
    ['Painter', '12, Avinashi Road', 4.5, 1234]);
});

test('listing with no rating and "No reviews"', () => {
  for (const status of ['No reviews', 'no review', 'No ratings yet', '0 reviews']) {
    assert.deepStrictEqual(pick(card({ rows: [status, 'Painter · 12, Avinashi Road'] })),
      ['Painter', '12, Avinashi Road', null, null], status);
    assert.deepStrictEqual(pick(card({ rows: [`${status} · Painter · 12, Avinashi Road`] })),
      ['Painter', '12, Avinashi Road', null, null], status);
  }
});

test('listing with no category', () => {
  for (const rows of [[], ['No reviews'], ['No reviews', 'Open 24 hours']]) {
    assert.deepStrictEqual(pick(card({ rows })), [null, null, null, null], rows.join('|'));
  }
});

test('listing with a category and no rating', () => {
  assert.deepStrictEqual(pick(card({ rows: ['Painter'] })), ['Painter', null, null, null]);
});
