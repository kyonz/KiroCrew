// <kc-admin-settings>: the administrator's settings area. A list of sections on
// the left (from GET /api/v1/admin/settings) and the chosen one on the right,
// at #/admin/settings/<section>. Each section is drawn by the element the
// server's registry names; a section with no element of its own gets the JSON
// editor, so a section added on the server shows here before its page exists.
// "Server" shows the values only server.json sets, read-only.
// Attributes: `section` (the one to show), `no-header`.

import { KcElement, button, errorMessage, h } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { settingsStyles } from './settings-common.js';

const ICONS = { sign_in: 'shield', users: 'users', branding: 'image', sandboxes: 'terminal', limits: 'gauge', run_as: 'key', server: 'server' };
const SERVER = 'server';
const BOOTSTRAP_KEYS = ['public_url', 'crew_domain', 'region', 'listen', 'tls', 'trusted_proxies', 'hosted_ui', 'dev_login'];

/** A section's label: the catalog's, else its id made readable. */
export function sectionTitle(id) {
  const key = `settings.${id}.title`;
  const text = t(key);
  return text === key ? id.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : text;
}

export class KcAdminSettings extends KcElement {
  static observedAttributes = ['section'];
  static styles = `
    ${settingsStyles}
    .layout { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: var(--_s8); align-items: start; }
    .tabs { position: sticky; top: var(--_s6); display: grid; gap: 2px; }
    .tab { display: flex; align-items: center; gap: var(--_s3); height: 36px; padding: 0 var(--_s3); border-radius: var(--_radius-sm); color: var(--_fg); text-decoration: none; font-weight: 500; }
    .tab .icon { color: var(--_muted); }
    .tab:hover { background: var(--_surface-hover); color: var(--_fg-strong); }
    .tab[aria-current="page"] { background: var(--_accent-subtle); color: var(--_accent-text); }
    .tab[aria-current="page"] .icon { color: var(--_accent-text); }
    .divider { height: 1px; background: var(--_border); margin: var(--_s2) var(--_s3); }
    dl { display: grid; grid-template-columns: minmax(140px, max-content) 1fr; gap: var(--_s3) var(--_s6); margin: 0; }
    dt { color: var(--_muted); font-size: 0.9em; }
    dd { margin: 0; color: var(--_fg-strong); font-family: var(--_font-mono); font-size: 0.9em; overflow-wrap: anywhere; }
    @media (max-width: 860px) {
      .layout { grid-template-columns: minmax(0, 1fr); }
      .tabs { position: static; display: flex; overflow-x: auto; gap: var(--_s1); }
      .tab { white-space: nowrap; }
      .divider { display: none; }
    }
  `;

  constructor() {
    super();
    this._list = null;
    this._error = null;
    this._pages = new Map();
  }

  attributeChangedCallback() {
    if (this._started) this.render();
  }

  get section() {
    return this.getAttribute('section') || '';
  }

  async load() {
    try {
      this._list = await this.api.settingsSections();
      this._error = null;
    } catch (err) {
      this._error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this._pages.clear();
    this.render();
  }

  current() {
    const ids = this._list ? this._list.sections.map((s) => s.id) : [];
    const wanted = this.section;
    if (wanted === SERVER || ids.includes(wanted)) return wanted;
    return ids[0] || SERVER;
  }

  render() {
    const header = h(
      'header',
      { class: 'page-head', part: 'header' },
      h('div', null, h('h1', { part: 'title', text: t('settings.title') }), h('p', { part: 'subtitle', text: t('settings.subtitle') })),
    );
    if (this._error && !this._list) {
      const forbidden = this._error.status === 403;
      this.paint(header, h('div', { class: 'banner', part: 'error', attrs: { role: 'alert' } }, icon(forbidden ? 'lock' : 'alert'), h('p', { class: 'grow', text: forbidden ? t('admin.forbidden') : errorMessage(this._error) }), forbidden ? null : button(t('common.retry'), { size: 'sm', onClick: () => this.load() })));
      return;
    }
    if (!this._list) {
      this.paint(header, h('div', { class: 'skeleton block', attrs: { 'aria-busy': 'true' } }));
      return;
    }
    const current = this.current();
    const tab = (id) =>
      h(
        'a',
        { class: 'tab', part: 'tab', href: `#/admin/settings/${id}`, attrs: { 'aria-current': id === current ? 'page' : undefined } },
        icon(ICONS[id] || 'sliders'),
        h('span', { text: sectionTitle(id) }),
      );
    const tabs = h(
      'nav',
      { class: 'tabs', part: 'tabs', attrs: { 'aria-label': t('settings.sections') } },
      this._list.sections.map((section) => tab(section.id)),
      h('div', { class: 'divider', attrs: { 'aria-hidden': 'true' } }),
      tab(SERVER),
    );
    const content = h('section', { class: 'content', part: 'section', attrs: { 'aria-label': sectionTitle(current) } }, this.pageFor(current));
    this.paint(header, h('div', { class: 'layout' }, tabs, content));
  }

  pageFor(id) {
    if (id === SERVER) return this.serverPage();
    let el = this._pages.get(id);
    if (!el) {
      const entry = this._list.sections.find((s) => s.id === id);
      const tag = entry && entry.component && customElements.get(entry.component) ? entry.component : 'kc-settings-json';
      el = document.createElement(tag);
      el.setAttribute('section', id);
      el.api = this._client;
      this._pages.set(id, el);
    }
    return el;
  }

  serverPage() {
    const values = this._list.bootstrap || {};
    const show = (value) => {
      if (value === undefined || value === null || value === '') return t('common.none');
      if (typeof value === 'boolean') return t(value ? 'settings.server.on' : 'settings.server.off');
      if (typeof value === 'object' && 'host' in value && 'port' in value) return `${value.host}:${value.port}`;
      return typeof value === 'object' ? JSON.stringify(value) : String(value);
    };
    return h(
      'div',
      { class: 'stack' },
      h('header', { class: 'section-head' }, h('div', null, h('h2', { text: t('settings.server.title') }), h('p', { text: t('settings.server.body') }))),
      h(
        'div',
        { class: 'panel card', part: 'bootstrap' },
        h('dl', null, BOOTSTRAP_KEYS.filter((key) => key in values).map((key) => [h('dt', { text: t(`settings.server.${key}`) }), h('dd', { text: show(values[key]) })])),
      ),
      h('div', { class: 'banner info' }, icon('info'), h('p', { class: 'grow', text: t('settings.server.note') })),
    );
  }
}
