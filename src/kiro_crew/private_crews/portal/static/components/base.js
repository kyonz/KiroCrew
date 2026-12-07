// What every portal element shares: the shadow root with the theme adopted, a
// DOM builder that never parses markup, the API client, events a host page can
// intercept, dialogs, toasts and formatting.

import { client as sharedClient } from '../api.js';
import { locale, t } from '../strings.js';
import { icon } from '../icons.js';
import { applyBranding, brandSheet } from '../brand.js';

// -- style sheets --------------------------------------------------------------

/** The theme tokens, filled from theme.css by `loadTheme()` before elements are defined. */
export const themeSheet = new CSSStyleSheet();
let themeLoading = null;

export function loadTheme() {
  if (!themeLoading) {
    const url = new URL('../theme.css', import.meta.url);
    themeLoading = fetch(url)
      .then((response) => (response.ok ? response.text() : ''))
      .then((text) => themeSheet.replace(text))
      .catch(() => themeSheet);
  }
  return themeLoading;
}

export function css(text) {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(text);
  return sheet;
}

const baseSheet = css(`
:host { display: block; font-family: var(--_font); font-size: var(--_font-size); line-height: 1.5; color: var(--_fg); }
:host([hidden]) { display: none; }
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
.icon { flex: none; display: block; }
h1, h2, h3, h4, p { margin: 0; }
h1, h2, h3, h4 { color: var(--_fg-strong); font-weight: 600; letter-spacing: -0.01em; }
a { color: var(--_accent-text); }
:focus-visible { outline: 2px solid var(--_focus); outline-offset: 2px; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
.muted { color: var(--_muted); }
.mono, code { font-family: var(--_font-mono); font-size: 0.92em; }

.btn { display: inline-flex; align-items: center; justify-content: center; gap: var(--_s2); height: 34px; padding: 0 var(--_s3); border: 1px solid var(--_border-strong); border-radius: var(--_radius-sm); background: var(--_surface); color: var(--_fg-strong); font: inherit; font-weight: 500; white-space: nowrap; cursor: pointer; text-decoration: none; transition: background-color .12s, border-color .12s, color .12s, box-shadow .12s, transform .12s cubic-bezier(.16, 1, .3, 1); box-shadow: var(--_shadow-sm); }
.btn:hover { background: var(--_surface-hover); }
.btn:active:not(:disabled), .icon-btn:active { transform: scale(.97); }
.btn:disabled, .btn[aria-disabled="true"] { opacity: .55; cursor: not-allowed; }
.btn.primary { background: var(--_accent); border-color: transparent; color: var(--_accent-fg); }
.btn.primary:hover:not(:disabled) { background: var(--_accent-hover); }
.btn.danger { background: var(--_danger); border-color: transparent; color: var(--_danger-fg); }
.btn.danger:hover:not(:disabled) { background: color-mix(in srgb, var(--_danger) 88%, #000); }
.btn.ghost { background: transparent; border-color: transparent; box-shadow: none; color: var(--_fg); }
.btn.ghost:hover:not(:disabled) { background: var(--_surface-hover); color: var(--_fg-strong); }
.btn.sm { height: 28px; padding: 0 var(--_s2); font-size: 0.93em; }
.btn.block { width: 100%; }
.icon-btn { display: inline-grid; place-items: center; width: 32px; height: 32px; padding: 0; border: 1px solid transparent; border-radius: var(--_radius-sm); background: transparent; color: var(--_muted); cursor: pointer; transition: background-color .12s, color .12s, transform .12s cubic-bezier(.16, 1, .3, 1); }
.icon-btn:hover { background: var(--_surface-hover); color: var(--_fg-strong); }
.icon-btn.sm { width: 28px; height: 28px; }
.spinner { width: 14px; height: 14px; border-radius: 50%; border: 2px solid currentColor; border-right-color: transparent; animation: kc-spin .7s linear infinite; flex: none; }
@keyframes kc-spin { to { transform: rotate(360deg); } }

.field { display: grid; gap: var(--_s1); }
.label { font-weight: 500; color: var(--_fg-strong); font-size: 0.93em; }
.hint { color: var(--_muted); font-size: 0.86em; }
.input, .select { width: 100%; height: 36px; padding: 0 var(--_s3); border: 1px solid var(--_border-strong); border-radius: var(--_radius-sm); background: var(--_surface); color: var(--_fg-strong); font: inherit; transition: border-color .12s, box-shadow .12s; }
.input::placeholder { color: var(--_muted); opacity: .8; }
.input:focus, .select:focus { outline: none; border-color: var(--_accent); box-shadow: 0 0 0 3px var(--_accent-subtle); }
.input[aria-invalid="true"] { border-color: var(--_danger); }
.select.sm { height: 30px; padding: 0 var(--_s2); width: auto; }
.search { position: relative; display: flex; align-items: center; }
.search .icon { position: absolute; left: 10px; color: var(--_muted); pointer-events: none; }
.search .input { padding-left: 32px; }
.error-text { color: var(--_danger); font-size: 0.9em; display: flex; gap: var(--_s2); align-items: center; }

.pill { display: inline-flex; align-items: center; gap: 6px; height: 22px; padding: 0 9px; border-radius: var(--_radius-pill); font-size: 0.8em; font-weight: 600; white-space: nowrap; color: var(--_tone, var(--_neutral)); background: color-mix(in srgb, var(--_tone, var(--_neutral)) 12%, transparent); }
.pill.ring { background: transparent; box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--_tone, var(--_neutral)) 38%, transparent); }
.pill.outline { background: transparent; border: 1px solid var(--_border); color: var(--_muted); font-weight: 500; }
.tone-ok { --_tone: var(--_ok); }
.tone-info { --_tone: var(--_info); }
.tone-warn { --_tone: var(--_warn); }
.tone-danger { --_tone: var(--_danger); }
.tone-neutral { --_tone: var(--_neutral); }
.tone-accent { --_tone: var(--_accent-text); }
.dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
.dot.pulse { animation: kc-pulse 1.4s ease-in-out infinite; }
@keyframes kc-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: .35; transform: scale(.8); } }

.page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--_s4); flex-wrap: wrap; margin-bottom: var(--_s6); }
.page-head h1 { font-size: 1.6em; line-height: 1.25; }
.page-head p { color: var(--_muted); margin-top: var(--_s1); max-width: 64ch; }
.page-head .actions { display: flex; gap: var(--_s2); align-items: center; }
:host([no-header]) .page-head { display: none; }

.panel { background: var(--_surface); border: 1px solid var(--_border); border-radius: var(--_radius-lg); box-shadow: var(--_shadow-sm); }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-weight: 500; font-size: 0.82em; color: var(--_muted); padding: var(--_s3) var(--_s4); border-bottom: 1px solid var(--_border); white-space: nowrap; background: var(--_surface-2); }
th:first-child { border-top-left-radius: var(--_radius-lg); }
th:last-child { border-top-right-radius: var(--_radius-lg); }
td { padding: var(--_s3) var(--_s4); border-bottom: 1px solid var(--_border); vertical-align: middle; }
tr:last-child td { border-bottom: none; }
tbody tr:hover td { background: color-mix(in srgb, var(--_surface-hover) 55%, transparent); }
td.num, th.num { text-align: right; }
td.actions { text-align: right; white-space: nowrap; }
.cell-main { color: var(--_fg-strong); font-weight: 500; }
.cell-sub { color: var(--_muted); font-size: 0.88em; }
.chips { display: flex; flex-wrap: wrap; gap: var(--_s1); }
.chip { display: inline-flex; align-items: center; height: 22px; padding: 0 8px; border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px solid var(--_border); color: var(--_fg); font-size: 0.82em; }

.avatar { display: inline-grid; place-items: center; width: 32px; height: 32px; border-radius: 50%; background: var(--_accent-subtle); color: var(--_accent-text); font-weight: 600; font-size: 0.8em; flex: none; letter-spacing: .02em; }
.avatar.sm { width: 26px; height: 26px; font-size: 0.72em; }
.avatar.square { border-radius: var(--_radius); }

.empty { display: grid; justify-items: center; gap: var(--_s2); text-align: center; padding: var(--_s12) var(--_s6); }
.empty-ghost { width: 72px; height: 72px; margin-bottom: var(--_s2); animation: kc-float 3s ease-in-out infinite; filter: drop-shadow(0 4px 4px rgba(0, 0, 0, 0.15)); }
.empty-ghost img { display: block; width: 100%; height: 100%; object-fit: contain; user-select: none; }
@keyframes kc-float { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-6px); } }
.empty .empty-icon { display: grid; place-items: center; width: 52px; height: 52px; border-radius: var(--_radius-lg); background: var(--_accent-subtle); color: var(--_accent-text); margin-bottom: var(--_s2); }
.empty h2, .empty h3 { font-size: 1.1em; }
.empty p { color: var(--_muted); max-width: 46ch; }
.empty .btn { margin-top: var(--_s3); }

.banner { display: flex; align-items: flex-start; gap: var(--_s3); padding: var(--_s3) var(--_s4); border-radius: var(--_radius); background: color-mix(in srgb, var(--_danger) 9%, var(--_surface)); border: 1px solid color-mix(in srgb, var(--_danger) 30%, transparent); color: var(--_fg-strong); }
.banner .icon { color: var(--_danger); margin-top: 2px; }
.banner.info { background: color-mix(in srgb, var(--_info) 8%, var(--_surface)); border-color: color-mix(in srgb, var(--_info) 28%, transparent); }
.banner.info .icon { color: var(--_info); }
.banner.warn { background: color-mix(in srgb, var(--_warn) 9%, var(--_surface)); border-color: color-mix(in srgb, var(--_warn) 30%, transparent); }
.banner.warn .icon { color: var(--_warn); }
.banner .grow { flex: 1; }

.skeleton { border-radius: var(--_radius-sm); background: linear-gradient(90deg, var(--_surface-2) 0%, var(--_surface-hover) 50%, var(--_surface-2) 100%); background-size: 200% 100%; animation: kc-shimmer 1.3s ease-in-out infinite; }
@keyframes kc-shimmer { from { background-position: 100% 0; } to { background-position: -100% 0; } }

.code { position: relative; display: flex; align-items: flex-start; gap: var(--_s2); padding: var(--_s3) var(--_s3) var(--_s3) var(--_s4); border-radius: var(--_radius); background: var(--_surface-2); border: 1px solid var(--_border); }
.code pre { flex: 1; margin: 0; font-family: var(--_font-mono); font-size: 0.86em; line-height: 1.6; color: var(--_fg-strong); white-space: pre-wrap; overflow-wrap: anywhere; padding-top: 4px; }

dialog.kc-dialog { padding: 0; border: 1px solid var(--_border); border-radius: var(--_radius-lg); background: var(--_surface); color: var(--_fg); box-shadow: var(--_shadow-lg); width: min(520px, calc(100vw - 24px)); max-height: calc(100vh - 48px); font: inherit; overflow: auto; }
dialog.kc-dialog.wide { width: min(640px, calc(100vw - 24px)); }
dialog.kc-dialog::backdrop { background: var(--_backdrop, rgba(20, 16, 28, 0.45)); backdrop-filter: blur(2px); animation: kc-fade-in .15s ease; }
/* The dashboard's dialog entrance (components/ui/dialog.tsx): fade and zoom in from 95%, 200 ms. */
dialog.kc-dialog[open] { animation: kc-dialog-in .2s ease; }
@keyframes kc-dialog-in { from { opacity: 0; transform: scale(.95); } }
@keyframes kc-fade-in { from { opacity: 0; } }
.dialog-head { display: flex; align-items: flex-start; gap: var(--_s3); padding: var(--_s5) var(--_s5) 0; }
.dialog-head .titles { flex: 1; min-width: 0; }
.dialog-head h2 { font-size: 1.15em; line-height: 1.35; overflow-wrap: anywhere; }
.dialog-head p { color: var(--_muted); margin-top: var(--_s1); font-size: 0.95em; }
.dialog-head .icon-btn { margin: -4px -6px 0 0; }
.dialog-body { display: grid; gap: var(--_s4); padding: var(--_s5); }
.dialog-foot { display: flex; justify-content: flex-end; gap: var(--_s2); padding: var(--_s4) var(--_s5); border-top: 1px solid var(--_border); background: var(--_surface-2); border-bottom-left-radius: var(--_radius-lg); border-bottom-right-radius: var(--_radius-lg); }

.toasts { position: fixed; inset: auto auto var(--_s5) 50%; transform: translateX(-50%); margin: 0; padding: 0; border: 0; background: transparent; overflow: visible; display: grid; gap: var(--_s2); justify-items: center; pointer-events: none; width: max-content; max-width: calc(100vw - 32px); }
.toasts:not(:popover-open) { display: none; }
.toast { pointer-events: auto; display: flex; align-items: center; gap: var(--_s3); padding: var(--_s2) var(--_s2) var(--_s2) var(--_s4); min-height: 42px; border-radius: var(--_radius); background: var(--_fg-strong); color: var(--_bg); box-shadow: var(--_shadow-lg); font-weight: 500; animation: kc-toast-in .3s cubic-bezier(.16, 1, .3, 1); }
.toast .icon { color: color-mix(in srgb, var(--_bg) 70%, var(--_ok)); }
.toast.danger .icon { color: color-mix(in srgb, var(--_bg) 40%, var(--_danger)); }
.toast .icon-btn { color: inherit; opacity: .7; }
.toast .icon-btn:hover { background: color-mix(in srgb, var(--_bg) 14%, transparent); color: inherit; opacity: 1; }
@keyframes kc-toast-in { from { opacity: 0; transform: translateY(12px); } }
/* The dashboard's boot ring (website/index.html #boot-loading): it fades in after 300 ms, so a quick load shows nothing. */
.boot-ring { width: 28px; height: 28px; border-radius: 50%; border: 3px solid var(--_border); border-top-color: var(--_accent); animation: kc-spin 900ms linear infinite, kc-fade-in 200ms ease 300ms both; }

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: .001ms !important; animation-iteration-count: 1 !important; transition-duration: .001ms !important; }
}
`);

const ownSheets = new WeakMap();

function sheetsFor(ctor) {
  if (!ownSheets.has(ctor)) ownSheets.set(ctor, ctor.styles ? [css(ctor.styles)] : []);
  return ownSheets.get(ctor);
}

// -- DOM building ----------------------------------------------------------------

/**
 * Build an element. `props` keys: `class`, `part`, `text` (textContent), `attrs`
 * (attributes), `dataset`, `on` (event listeners); anything else is set as a
 * property (`value`, `type`, `disabled`, `href`…). Children are nodes, strings
 * (as text), arrays, or null/false (skipped). Nothing here ever parses markup.
 */
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') el.className = Array.isArray(value) ? value.filter(Boolean).join(' ') : value;
      else if (key === 'part') el.setAttribute('part', value);
      else if (key === 'text') el.textContent = String(value);
      else if (key === 'attrs') for (const [name, v] of Object.entries(value)) {
        if (v !== undefined && v !== null && v !== false) el.setAttribute(name, v === true ? '' : String(v));
      }
      else if (key === 'dataset') Object.assign(el.dataset, value);
      else if (key === 'on') for (const [type, fn] of Object.entries(value)) el.addEventListener(type, fn);
      else el[key] = value;
    }
  }
  append(el, children);
  return el;
}

function append(parent, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) append(parent, child);
    else parent.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

/** A button with an optional leading icon. */
export function button(label, { kind = '', size = '', iconName = '', onClick, part, attrs, type = 'button', disabled = false } = {}) {
  return h(
    'button',
    { type, class: ['btn', kind, size], part: part || 'button', on: onClick ? { click: onClick } : undefined, attrs, disabled },
    iconName ? icon(iconName) : null,
    label ? h('span', { text: label }) : null,
  );
}

/** A square icon-only button; `label` is its accessible name and tooltip. */
export function iconButton(name, label, { onClick, size = '', part = 'icon-button', attrs } = {}) {
  return h(
    'button',
    { type: 'button', class: ['icon-btn', size], part, title: label, attrs: { 'aria-label': label, ...(attrs || {}) }, on: onClick ? { click: onClick } : undefined },
    icon(name),
  );
}

/** While `promise` runs, `btn` is disabled and shows a spinner (and `busyLabel`). */
export async function withBusy(btn, promise, busyLabel) {
  const children = [...btn.childNodes];
  btn.disabled = true;
  btn.setAttribute('aria-busy', 'true');
  btn.replaceChildren(h('span', { class: 'spinner', attrs: { 'aria-hidden': 'true' } }), busyLabel ? h('span', { text: busyLabel }) : children.filter((n) => n.nodeName === 'SPAN'));
  try {
    return await promise;
  } finally {
    btn.disabled = false;
    btn.removeAttribute('aria-busy');
    btn.replaceChildren(...children);
  }
}

// -- values ------------------------------------------------------------------

/** Epoch milliseconds for an API time (epoch seconds, epoch ms or ISO text); 0 if none. */
export function toMillis(value) {
  if (value === null || value === undefined || value === '' || value === 0) return 0;
  if (typeof value === 'number') return value < 1e12 ? value * 1000 : value;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}

const UNITS = [
  ['year', 365 * 24 * 3600],
  ['month', 30 * 24 * 3600],
  ['week', 7 * 24 * 3600],
  ['day', 24 * 3600],
  ['hour', 3600],
  ['minute', 60],
];

/** "3 minutes ago" / "in 2 hours", or `fallback` for no time. */
export function relativeTime(value, fallback = '') {
  const ms = toMillis(value);
  if (!ms) return fallback;
  const seconds = Math.round((ms - Date.now()) / 1000);
  const abs = Math.abs(seconds);
  if (abs < 45) return t('time.just_now');
  const format = new Intl.RelativeTimeFormat(locale(), { numeric: 'auto' });
  for (const [unit, size] of UNITS) {
    if (abs >= size || unit === 'minute') return format.format(Math.round(seconds / size), unit);
  }
  return fallback;
}

export function absoluteTime(value, fallback = '') {
  const ms = toMillis(value);
  if (!ms) return fallback;
  return new Intl.DateTimeFormat(locale(), { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(ms));
}

/** A `<time>` showing relative time, with the absolute time as its tooltip. */
export function timeEl(value, fallback = '') {
  const ms = toMillis(value);
  if (!ms) return h('span', { class: 'muted', text: fallback });
  return h('time', { attrs: { datetime: new Date(ms).toISOString() }, title: absoluteTime(ms), text: relativeTime(ms) });
}

export function initials(name) {
  // For an address, only the part before `@` names the person ("linus@example.com" is "LI").
  const words = String(name || '').trim().split('@')[0].split(/[\s._-]+/).filter(Boolean);
  if (!words.length) return '?';
  const first = [...words[0]][0] || '';
  const second = words.length > 1 ? [...words[words.length - 1]][0] || '' : [...words[0]][1] || '';
  return (first + second).toUpperCase();
}

/** `value` if it is an http(s) URL (absolute, or relative to the page), else ''. */
export function safeHttpUrl(value, base) {
  if (typeof value !== 'string' || !value) return '';
  try {
    const url = new URL(value, base || document.baseURI);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
  } catch {
    return '';
  }
}

/** The organization's support link from GET /api/v1/info: an `https:` URL, else `''`. */
export function supportUrl(info) {
  const url = info ? safeHttpUrl(info.support_url) : '';
  return url.startsWith('https:') ? url : '';
}

/** Whether to credit the upstream product: a renamed portal whose info did not turn it off. */
export function showPoweredBy(info, productName, defaultName) {
  return Boolean(info) && info.show_powered_by !== false && productName !== defaultName;
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = h('textarea', { value: text, attrs: { readonly: true, 'aria-hidden': 'true' } });
    area.className = 'sr-only';
    document.body.append(area);
    area.select();
    let done = false;
    try {
      done = document.execCommand('copy');
    } catch {
      done = false;
    }
    area.remove();
    return done;
  }
}

/** The text to show a person for a failed request. */
export function errorMessage(err) {
  if (!err) return t('error.generic');
  if (err.code === 'network') return t('error.network');
  if (err.message && err.status && err.message !== `HTTP ${err.status}`) return err.message;
  if (err.status === 401) return t('error.unauthorized');
  if (err.status === 403) return t('error.forbidden');
  if (err.status === 404) return t('error.not_found');
  return t('error.generic');
}

/** The element that has focus, looking through open shadow roots. */
export function deepActiveElement() {
  let active = document.activeElement;
  while (active && active.shadowRoot && active.shadowRoot.activeElement) active = active.shadowRoot.activeElement;
  return active;
}

// -- dialogs -----------------------------------------------------------------

/**
 * A modal `<dialog>` in `root`: title, optional subtitle, body nodes and footer
 * nodes. The native dialog traps focus and closes on Escape; focus returns to
 * whatever had it when the dialog opened. Removed from the DOM once closed.
 */
export function modal(root, { title, subtitle = '', body = [], footer = [], wide = false, part = 'dialog', labelledBy = '', onClose, onSubmit } = {}) {
  const titleId = `kc-dlg-${Math.random().toString(36).slice(2, 10)}`;
  const dialog = h(
    'dialog',
    { class: ['kc-dialog', wide && 'wide'], part, attrs: { 'aria-labelledby': labelledBy || titleId } },
  );
  const head = h(
    'header',
    { class: 'dialog-head', part: 'dialog-header' },
    h('div', { class: 'titles' }, h('h2', { id: titleId, text: title }), subtitle ? h('p', { text: subtitle }) : null),
    iconButton('x', t('common.close'), { onClick: () => dialog.close(), part: 'dialog-close' }),
  );
  const bodyEl = h('div', { class: 'dialog-body', part: 'dialog-body' }, body);
  const footEl = footer && footer.length ? h('footer', { class: 'dialog-foot', part: 'dialog-footer' }, footer) : null;
  // With `onSubmit`, body and footer form one <form>: Enter in a field and a
  // footer `type=submit` button both submit it.
  dialog.append(head);
  const container = onSubmit ? h('form', { class: 'dialog-form', part: 'form', attrs: { novalidate: true } }) : dialog;
  container.append(bodyEl);
  if (footEl) container.append(footEl);
  if (onSubmit) {
    dialog.append(container);
    container.addEventListener('submit', (event) => {
      event.preventDefault();
      onSubmit(event);
    });
  }
  const opener = deepActiveElement();
  dialog.addEventListener('close', () => {
    dialog.remove();
    if (onClose) onClose(dialog.returnValue);
    if (opener && opener.isConnected && typeof opener.focus === 'function') opener.focus();
  });
  // A click on the backdrop lands on the dialog element itself.
  dialog.addEventListener('mousedown', (event) => {
    if (event.target === dialog) {
      const box = dialog.getBoundingClientRect();
      const inside = event.clientX >= box.left && event.clientX <= box.right && event.clientY >= box.top && event.clientY <= box.bottom;
      if (!inside) dialog.close();
    }
  });
  root.append(dialog);
  dialog.showModal();
  const first = dialog.querySelector('[autofocus]');
  if (first) first.focus();
  return { dialog, form: onSubmit ? container : null, body: bodyEl, footer: footEl, close: (value) => dialog.close(value) };
}

/** Ask a yes/no question; resolves true when confirmed. */
export function confirmDialog(root, { title, body, confirmLabel, danger = false }) {
  return new Promise((resolve) => {
    let confirmed = false;
    const ok = button(confirmLabel, { kind: danger ? 'danger' : 'primary', part: 'confirm-button' });
    const cancel = button(t('common.cancel'), { part: 'cancel-button' });
    const handle = modal(root, {
      title,
      body: body ? [h('p', { class: 'muted', text: body })] : [],
      footer: [cancel, ok],
      part: 'confirm-dialog',
      onClose: () => resolve(confirmed),
    });
    cancel.addEventListener('click', () => handle.close());
    ok.addEventListener('click', () => {
      confirmed = true;
      handle.close();
    });
    cancel.focus();
  });
}

// -- the base element ---------------------------------------------------------

const brandedClients = new WeakSet();

/**
 * Read the organization's branding once per API client, so an element placed
 * alone on a host page still takes the mascot switch and the accent colour.
 */
function loadBranding(api) {
  if (!api || brandedClients.has(api)) return;
  brandedClients.add(api);
  api.info().then(applyBranding, () => brandedClients.delete(api));
}

export class KcElement extends HTMLElement {
  /** The element's own CSS, adopted after the theme and the shared base sheet. */
  static styles = '';

  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.shadowRoot.adoptedStyleSheets = [themeSheet, brandSheet, baseSheet, ...sheetsFor(this.constructor)];
    this._client = null;
    this._started = false;
    this._onStringsChanged = () => {
      if (this.isConnected) this.render();
    };
  }

  /** The API client: the shared one from api.js unless one was assigned. */
  get api() {
    return this._client || sharedClient;
  }

  set api(value) {
    this._client = value || null;
    if (this._started) this.load();
  }

  connectedCallback() {
    document.addEventListener('kc-strings-changed', this._onStringsChanged);
    if (!this._started) {
      this._started = true;
      loadBranding(this.api);
      this.render();
      this.load();
    }
    this.resume();
  }

  disconnectedCallback() {
    document.removeEventListener('kc-strings-changed', this._onStringsChanged);
    this.pause();
  }

  /** Fetch whatever the element shows. */
  load() {}

  /** Build the shadow DOM from the element's state. */
  render() {}

  /** Connected again after a move: restart timers. */
  resume() {}

  /** Disconnected: stop timers. */
  pause() {}

  /** Replace the shadow root's content, keeping focus on the same `data-focus-key`. */
  paint(...nodes) {
    const active = this.shadowRoot.activeElement;
    const key = active && active.dataset ? active.dataset.focusKey : '';
    // Open dialogs, toasts and `data-keep` hosts stay where they are: taking a
    // modal dialog out of the document drops it from the top layer, and putting
    // it back shows it as a plain in-flow box.
    // `:scope` matches nothing on a ShadowRoot, so the top-level children are
    // tested one by one.
    const kept = (node) => node instanceof Element && node.matches('dialog[open], .toasts, [data-keep]');
    for (const node of [...this.shadowRoot.childNodes]) if (!kept(node)) node.remove();
    const fragment = document.createDocumentFragment();
    append(fragment, nodes);
    this.shadowRoot.insertBefore(fragment, this.shadowRoot.firstChild);
    if (key) {
      const again = this.shadowRoot.querySelector(`[data-focus-key="${CSS.escape(key)}"]`);
      if (again) again.focus();
    }
  }

  /**
   * Fire `type` (bubbling, composed). With `cancelable`, a host listener that
   * calls preventDefault() stops the element's own default action, and this
   * returns false.
   */
  emit(type, detail = {}, { cancelable = false } = {}) {
    return this.dispatchEvent(new CustomEvent(type, { detail, bubbles: true, composed: true, cancelable }));
  }

  /** Tell the person something happened (`kc-notify`; shown here unless a host takes it). */
  notify(message, tone = 'ok') {
    if (this.emit('kc-notify', { message, tone }, { cancelable: true })) showToast(this.shadowRoot, message, tone);
  }

  /** Report a failed action (`kc-error`; shown here unless a host takes it). */
  fail(error, action = '') {
    const message = errorMessage(error);
    const detail = { error, action, message, code: error && error.code, status: error && error.status };
    if (this.emit('kc-error', detail, { cancelable: true })) showToast(this.shadowRoot, message, 'danger');
  }

  get noHeader() {
    return this.hasAttribute('no-header');
  }
}

/** A short-lived message at the bottom of the viewport, announced politely. */
export function showToast(root, message, tone = 'ok', { timeout = 4200 } = {}) {
  let region = [...root.children].find((node) => node.classList.contains('toasts'));
  if (!region) {
    // A manual popover sits in the top layer, so a toast shows above an open
    // modal dialog too.
    region = h('div', { class: 'toasts', part: 'toasts', attrs: { role: 'status', 'aria-live': 'polite', popover: 'manual' } });
    root.append(region);
  }
  const toast = h(
    'div',
    { class: ['toast', tone], part: `toast toast-${tone}` },
    icon(tone === 'danger' ? 'alert' : 'check'),
    h('span', { text: message }),
  );
  const dismiss = () => {
    toast.remove();
    if (!region.children.length && region.matches(':popover-open')) region.hidePopover();
  };
  toast.append(iconButton('x', t('error.dismiss'), { onClick: dismiss, size: 'sm' }));
  region.append(toast);
  while (region.children.length > 3) region.firstElementChild.remove();
  // Re-show to move the region above anything opened since.
  if (region.matches(':popover-open')) region.hidePopover();
  region.showPopover();
  setTimeout(dismiss, tone === 'danger' ? timeout * 1.6 : timeout);
  return toast;
}

/** Define `name` once; a second registration (two bundles on a page) is a no-op. */
export function define(name, ctor) {
  if (!customElements.get(name)) customElements.define(name, ctor);
}
