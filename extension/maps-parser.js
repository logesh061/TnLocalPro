// Google Maps extraction. Selectors were taken from real en-IN pages; see
// docs/MAPS-EXTRACTION.md. Reads the DOM only: never clicks or scrolls.
(function (root) {
  'use strict';
  const HOSTS = new Map([
    ['www.google.com', 'www.google.com'], ['google.com', 'www.google.com'],
    ['www.google.co.in', 'www.google.co.in'], ['google.co.in', 'www.google.co.in'],
  ]);

  // Indian numbers only. A landline must start with 0 or +91, so that ratings, review
  // counts, PIN codes and door numbers are not mistaken for phone numbers.
  const PHONE = new RegExp(
    '(?<![\\w+.,])(?:' +
    '1(?:800|860)(?:[ -]?\\d){6,7}' +                                   // toll-free
    '|(?:(?:\\+91|0091)[ -]?|0)?[6-9]\\d{4}[ -]?\\d{5}' +               // mobile
    '|(?:(?:\\+91|0091)[ -]?\\(?0?|\\(?0)[1-9]\\d{1,3}\\)?[ -]?\\d{2,4}[ -]?\\d{3,4}' + // landline
    ')(?!\\w|[.,]\\d)', 'g');

  function nationalDigits(value) {
    let digits = value.replace(/\D/g, '');
    if (/^1(800|860)\d{6,7}$/.test(digits)) return digits;
    if (value.trim().startsWith('+91') || digits.startsWith('0091')) digits = digits.replace(/^(00)?91/, '');
    digits = digits.replace(/^0/, '');
    return /^[2-9]\d{9}$/.test(digits) ? digits : null;
  }

  // Returns every number as displayed, without repeats. Normalising is the server's job.
  function phones(value) {
    if (typeof value !== 'string') return [];
    // One-for-one replacements keep offsets, so the original text can be sliced back out.
    const plain = value.replace(/[   ]/g, ' ').replace(/[‐-–]/g, '-');
    const found = new Map();
    for (const match of plain.matchAll(PHONE)) {
      const key = nationalDigits(match[0]);
      if (key && !found.has(key)) found.set(key, value.slice(match.index, match.index + match[0].length));
    }
    return [...found.values()].slice(0, 5);
  }

  function parse(value) {
    try { return new URL(value, 'https://www.google.com'); } catch { return null; }
  }
  const decode = value => { try { return decodeURIComponent(value); } catch { return value; } };

  function mapsUrl(value) {
    if (typeof value !== 'string' || !value) return null;
    const url = parse(value);
    if (!url || !HOSTS.has(url.hostname) || !url.pathname.startsWith('/maps/')) return null;
    url.protocol = 'https:';
    url.hostname = HOSTS.get(url.hostname);
    url.hash = '';
    for (const key of ['entry', 'g_ep', 'hl', 'authuser']) url.searchParams.delete(key);
    return url.href;
  }

  // Place ID (ChIJ...) and feature ID (0x..:0x..) are different identifiers; never mixed.
  function placeId(value) {
    const url = parse(value);
    if (!url) return null;
    const found = url.searchParams.get('query_place_id') || url.searchParams.get('place_id') ||
      decode(url.pathname + url.search).match(/!19s(ChIJ[\w-]+)/)?.[1];
    return found && /^[\w-]{10,200}$/.test(found) ? found : null;
  }
  function featureId(value) {
    const url = parse(value);
    if (!url) return null;
    const feature = /^0x[0-9a-f]+:0x[0-9a-f]+$/i;
    const direct = url.searchParams.get('ftid');
    if (direct && feature.test(direct)) return direct;
    return decode(url.pathname + url.search).match(/!1s(0x[0-9a-f]+:0x[0-9a-f]+)/i)?.[1] || null;
  }

  // Only the !3d!4d pin. "@lat,lng,15z" is where the map is looking, not the business.
  function coordinates(value) {
    const none = { latitude: null, longitude: null };
    const url = parse(value);
    if (!url || !url.pathname.startsWith('/maps/place/')) return none;
    const pins = [...decode(url.pathname + url.search).matchAll(/!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)(?=!|\?|&|\/|$)/g)];
    if (!pins.length || new Set(pins.map(pin => pin[0])).size > 1) return none;
    const latitude = Number(pins[0][1]), longitude = Number(pins[0][2]);
    return Math.abs(latitude) <= 90 && Math.abs(longitude) <= 180 ? { latitude, longitude } : none;
  }

  function nameFromUrl(value) {
    const part = parse(value)?.pathname.match(/^\/maps\/place\/([^/@]+)/)?.[1];
    return part ? decode(part.replace(/\+/g, ' ')).trim() || null : null;
  }

  function website(href) {
    if (typeof href !== 'string' || !href) return null;
    try {
      let url = new URL(href, 'https://www.google.com');
      if (HOSTS.has(url.hostname) && url.pathname === '/url') url = new URL(url.searchParams.get('q') || url.searchParams.get('url'));
      if (/(^|\.)(googleadservices\.com|doubleclick\.net|googlesyndication\.com)$/.test(url.hostname)) return null;
      if (!['http:', 'https:'].includes(url.protocol) || /(^|\.)google\.[a-z.]+$/.test(url.hostname) || url.username || url.password) return null;
      return url.href;
    } catch { return null; }
  }

  // Addresses are kept exactly as shown; only a leading "Address:" label is removed.
  const address = value => (typeof value === 'string' ? value.replace(/^\s*Address:\s*/i, '').trim() : '') || null;

  // For text taken from a rating or review element only, never from a whole card.
  function rating(value) {
    const match = String(value ?? '').match(/^\s*([0-5](?:\.\d)?)(?=\s*(?:stars?\b|\(|$))/i);
    return match && Number(match[1]) <= 5 ? Number(match[1]) : null;
  }
  function reviewCount(value) {
    const match = String(value ?? '').match(/\(([\d,]+)\)|(?<![\d.])(\d[\d,]*)\s+reviews?\b/i);
    return match ? Number((match[1] || match[2]).replace(/,/g, '')) : null;
  }

  // The expected query is the one the server stored on the capture session.
  function matchesSearch(location, expectedQuery) {
    const url = parse(location);
    if (!url || !mapsUrl(url.href)) return false;
    if (url.pathname.startsWith('/maps/place/')) return true; // Manual profile viewing.
    if (!url.pathname.startsWith('/maps/search/')) return false;
    const query = url.searchParams.get('query') || decode(url.pathname.slice('/maps/search/'.length).split('/')[0].replace(/\+/g, ' '));
    const key = text => String(text ?? '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, '');
    return !!key(expectedQuery) && key(query) === key(expectedQuery);
  }

  // --- DOM extraction ---
  const text = element => (element?.textContent || '').replace(/\s+/g, ' ').trim();
  const CARD = 'div.Nv2PK, div[role="article"]';
  const HOURS = /^(Open|Closed|Closes|Opens|Temporarily closed|Permanently closed)\b/i;

  // Shown where the rating would be; never a category or an address.
  const REVIEW_STATUS = /^(no (reviews?|ratings?)( yet)?|\d[\d,]* (reviews?|ratings?))$/i;

  // The leaf row without rating or hours reads "Category · [icon ·] street".
  function categoryAndAddress(node) {
    for (const row of node.querySelectorAll('div.W4Efsd')) {
      if (row.querySelector('div.W4Efsd, .MW4etd, .UsdlK') || HOURS.test(text(row))) continue;
      const parts = text(row).split('·').map(part => part.replace(/\p{Co}/gu, '').trim())
        .filter(part => part && !REVIEW_STATUS.test(part));
      if (parts.length) return { category: parts[0], address: parts.length > 1 ? parts.at(-1) : null };
    }
    return { category: null, address: null };
  }

  function record(url, values) {
    return {
      source: 'google_maps_browser', maps_url: url, place_id: placeId(url), feature_id: featureId(url),
      ...coordinates(url), ...values,
    };
  }

  // Any one marker is enough; the ad link works whatever the interface language.
  const isSponsored = node => !!node.querySelector(
    'h1[aria-label="Sponsored"], button[aria-label^="Why this ad"], a[href*="/aclk"]');

  // A results-list card. Its address is only the street part Maps shows there.
  function card(node) {
    const anchor = node.querySelector('a.hfpxzc, a[href*="/maps/place/"]');
    const url = mapsUrl(anchor?.getAttribute('href'));
    if (!url || !new URL(url).pathname.startsWith('/maps/place/')) return null;
    const name = text(node.querySelector('.qBF1Pd')) || anchor.getAttribute('aria-label')?.trim();
    if (!name) return null;
    const numbers = phones(text(node.querySelector('.UsdlK')));
    return record(url, {
      business_name: name.slice(0, 250), phone_raw: numbers[0] ?? null, phones: numbers.slice(1),
      website: website(node.querySelector('a[data-value="Website"]')?.getAttribute('href')),
      rating: rating(text(node.querySelector('.MW4etd'))), review_count: reviewCount(text(node.querySelector('.UY7F9'))),
      ...categoryAndAddress(node), is_sponsored: isSponsored(node),
    });
  }

  function scan(node) {
    if (!node?.querySelectorAll) return [];
    const cards = new Set(node.querySelectorAll(CARD));
    const own = node.closest?.(CARD);
    if (own) cards.add(own);
    const found = new Map();
    for (const item of [...cards].map(card).filter(Boolean)) found.set(item.feature_id || item.maps_url, item);
    return [...found.values()];
  }

  // The open business panel. Everything is read inside it, because the results list
  // (with other businesses' phones and websites) stays on the same page.
  function profile(document, location) {
    const heading = document.querySelector('h1.DUwDvf');
    const panel = heading?.closest('[role="main"]');
    const url = mapsUrl(location);
    if (!panel || !url || !new URL(url).pathname.startsWith('/maps/place/')) return null;
    const name = text(heading);
    // Right after switching listings the address bar can be ahead of the panel.
    const fromUrl = nameFromUrl(url);
    const key = value => value.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, '');
    if (!name || (fromUrl && key(fromUrl) !== key(name))) return null;
    const item = selector => panel.querySelector(selector);
    const numbers = [...new Set([...panel.querySelectorAll('[data-item-id^="phone:tel:"]')]
      .flatMap(element => phones(element.getAttribute('aria-label') || text(element))))];
    const summary = item('div.F7nice');
    // A live place URL may lack the Place ID or pin. Borrow them only from a list link
    // with the same feature ID; matching by name could pick another branch.
    const id = featureId(url);
    const twin = id && [...document.querySelectorAll('a[href*="/maps/place/"]')]
      .map(link => mapsUrl(link.getAttribute('href'))).find(href => href && featureId(href) === id);
    const result = record(url, {
      business_name: name.slice(0, 250), phone_raw: numbers[0] ?? null, phones: numbers.slice(1, 6),
      website: website(item('a[data-item-id="authority"]')?.getAttribute('href')),
      address: address(item('[data-item-id="address"]')?.getAttribute('aria-label')),
      category: text(item('button.DkEaL')) || null,
      rating: rating(summary?.querySelector('[role="img"][aria-label*="star" i]')?.getAttribute('aria-label')),
      review_count: reviewCount(summary?.querySelector('[aria-label*="review" i]')?.getAttribute('aria-label')),
      is_sponsored: null, // Not observable on the panel.
    });
    if (twin) {
      result.place_id ??= placeId(twin);
      if (result.latitude === null) Object.assign(result, coordinates(twin));
    }
    return result;
  }

  const api = { card, scan, profile, phones, mapsUrl, placeId, featureId, coordinates, nameFromUrl, website, address, rating, reviewCount, matchesSearch };
  root.TnMaps = api;
  if (typeof module !== 'undefined') module.exports = api;
})(globalThis);
