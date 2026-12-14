// Progressive enhancement only: every step also works without JavaScript.
'use strict';
const form = document.querySelector('[data-enquiry]');
const KEEP = 'enquiry-language-switch';

if (form) {
  const controls = () => [...form.elements].filter(
    el => el.name && !['hidden', 'file', 'submit', 'checkbox'].includes(el.type));

  // Switching language reloads the page; carry the typed values across, then erase them.
  const saved = sessionStorage.getItem(KEEP);
  sessionStorage.removeItem(KEEP);
  if (saved) {
    const values = JSON.parse(saved);
    controls().forEach(el => { if (values[el.name] !== undefined) el.value = values[el.name]; });
  }
  document.querySelector('[data-language]').addEventListener('submit', () => {
    sessionStorage.setItem(KEEP, JSON.stringify(Object.fromEntries(controls().map(el => [el.name, el.value]))));
  });

  // Show only the localities / work types that belong to the chosen district / service.
  form.querySelectorAll('select[data-filter]').forEach(select => {
    const parent = form.elements[select.dataset.filter];
    const groups = [...select.querySelectorAll('optgroup')];
    const apply = () => {
      const value = select.value;
      groups.forEach(group => group.remove());
      groups.filter(group => group.dataset.group === parent.value).forEach(group => select.append(group));
      select.value = value;
      if (select.selectedIndex < 0) select.value = '';
    };
    // Read the selection before removing anything.
    apply();
    parent.addEventListener('change', apply);
  });

  const other = form.querySelector('[data-other]');
  const toggleOther = () => {
    const show = form.elements.location.value === other.dataset.other;
    other.hidden = !show;
    form.elements.location_other.required = show;
  };
  toggleOther();
  form.elements.location.addEventListener('change', toggleOther);
  form.elements.district.addEventListener('change', toggleOther);

  // Check files before a slow mobile upload.
  const files = form.elements.images;
  files.addEventListener('change', () => {
    const list = [...files.files];
    files.setCustomValidity(list.length > 3 ? form.dataset.countError
      : list.some(file => file.size > 5 * 1024 * 1024) ? form.dataset.sizeError : '');
    files.reportValidity();
  });
}

// Prevent double taps and show progress.
document.querySelectorAll('form[data-busy]').forEach(el => el.addEventListener('submit', () => {
  const button = el.querySelector('button:not([name])');
  setTimeout(() => { button.disabled = true; button.textContent = el.dataset.busy; });
}));
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });

const resend = document.querySelector('[data-cooldown]');
if (resend) {
  let left = Number(resend.dataset.cooldown);
  const note = document.querySelector('[data-wait]');
  resend.disabled = true;
  const timer = setInterval(() => {
    left -= 1;
    note.textContent = note.dataset.wait.replace('%s', left);
    if (left <= 0) { clearInterval(timer); resend.disabled = false; note.hidden = true; }
  }, 1000);
}
