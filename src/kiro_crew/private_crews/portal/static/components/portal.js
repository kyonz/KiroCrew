// <kc-portal>: the whole hosted app. Signs the member in, then shows a sidebar
// and one page per hash route:
//
//   #/crews (default)  #/tokens  #/admin/members  #/admin/runners  #/admin/audit
//   #/admin/settings/<section>             the settings area
//   #/open/<crew id>?path=<session path>   opens a Crew for whoever follows it
//   #/set-password?token=<token>           a one-time set-password link
//
// A server with no administrator yet shows only the setup screen; once setup
// signs the first administrator in, the portal opens Settings.
//
// Branding (product name, accent, logo, support link and the powered-by
// credit) comes from GET /api/v1/info; an accent
// a host page already set with `--kc-accent` wins. Toasts for every component
// inside it are shown here. Fires `kc-route` on each page change and
// `kc-signed-out` after sign-out.
//
// The ghost mascot (ghost-art.js) plays the boot splash over the first load in
// a tab, marks the brand, and cheers when setup finishes; `mascot: false` in the
// branding turns every ghost off.

import { KcElement, button, errorMessage, h, iconButton, initials, safeHttpUrl, showPoweredBy, showToast, supportUrl } from './base.js';
import { openCrew } from './crew-card.js';
import { product, setProductName, t } from '../strings.js';
import { icon } from '../icons.js';
import { applyBranding, emptyArt, kiroGhost, mascotOn } from './ghost-art.js';

/** The tab already played the boot splash: a reload goes straight to the page. */
const SPLASH_SEEN = 'kc-ghost-splash-seen';

const PAGES = {
  crews: { tag: 'kc-crew-list', title: 'nav.crews', icon: 'crew' },
  tokens: { tag: 'kc-token-list', title: 'nav.tokens', icon: 'key' },
  'admin/members': { tag: 'kc-admin-members', title: 'nav.members', icon: 'users', admin: true },
  'admin/runners': { tag: 'kc-admin-runners', title: 'nav.runners', icon: 'server', admin: true },
  'admin/audit': { tag: 'kc-audit-log', title: 'nav.audit', icon: 'scroll', admin: true },
  'admin/settings': { tag: 'kc-admin-settings', title: 'nav.settings', icon: 'sliders', admin: true },
};

export function parseRoute(hash) {
  const raw = (hash || '').replace(/^#/, '');
  const [pathPart, queryPart = ''] = raw.split('?');
  const path = pathPart.replace(/^\/+|\/+$/g, '');
  const query = new URLSearchParams(queryPart);
  if (path.startsWith('open/')) return { name: 'open', id: decodeURIComponent(path.slice(5)), path: query.get('path') || '' };
  if (path === 'set-password') return { name: 'set-password', token: query.get('token') || '' };
  if (path === 'admin/settings' || path.startsWith('admin/settings/')) return { name: 'admin/settings', section: path.slice('admin/settings/'.length) };
  if (!path) return { name: 'crews' };
  return { name: path };
}

export class KcPortal extends KcElement {
  static styles = `
    :host { display: block; min-height: 100vh; background: var(--_bg); }
    .layout { display: grid; grid-template-columns: var(--_sidebar-width) minmax(0, 1fr); min-height: 100vh; }
    .sidebar { position: sticky; top: 0; height: 100vh; display: flex; flex-direction: column; gap: var(--_s6); padding: var(--_s5) var(--_s3); background: var(--_sidebar); border-right: 1px solid var(--_border); }
    .brand { display: flex; align-items: center; gap: var(--_s3); padding: 0 var(--_s2); min-height: 36px; text-decoration: none; color: inherit; border-radius: var(--_radius-sm); }
    .brand .logo { width: 30px; height: 30px; border-radius: var(--_radius-sm); object-fit: contain; }
    .brand .mark { display: grid; place-items: center; width: 30px; height: 30px; border-radius: var(--_radius-sm); background: var(--_accent); color: var(--_accent-fg); flex: none; }
    .brand .mark .kiro-ghost { width: 17px; height: 22px; display: block; overflow: visible; transition: transform .35s cubic-bezier(.34, 1.56, .64, 1); }
    .brand:hover .mark .kiro-ghost { transform: translateY(-2px) rotate(-6deg); }
    .brand span { font-weight: 650; color: var(--_fg-strong); font-size: 1.02em; letter-spacing: -0.01em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    nav { display: grid; gap: var(--_s5); flex: 1; align-content: start; overflow-y: auto; }
    .group { display: grid; gap: 2px; }
    .group-title { padding: 0 var(--_s3); margin-bottom: var(--_s1); font-size: 0.74em; font-weight: 600; text-transform: uppercase; letter-spacing: .07em; color: var(--_muted); }
    .nav-link { display: flex; align-items: center; gap: var(--_s3); height: 36px; padding: 0 var(--_s3); border-radius: var(--_radius-sm); color: var(--_fg); text-decoration: none; font-weight: 500; transition: background-color .12s, color .12s; }
    .nav-link .icon { color: var(--_muted); }
    .nav-link:hover { background: var(--_surface-hover); color: var(--_fg-strong); }
    .nav-link[aria-current="page"] { background: var(--_accent-subtle); color: var(--_accent-text); }
    .nav-link[aria-current="page"] .icon { color: var(--_accent-text); }
    .support { display: grid; gap: 2px; padding: 0 var(--_s3); font-size: 0.82em; color: var(--_muted); }
    .support a { color: var(--_accent-text); }
    .user { display: flex; align-items: center; gap: var(--_s3); padding: var(--_s3) var(--_s2) 0; border-top: 1px solid var(--_border); }
    .user .who { flex: 1; min-width: 0; display: grid; }
    .user .who span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .user .who span:first-child { color: var(--_fg-strong); font-weight: 500; font-size: 0.93em; }
    .user .who span:last-child { color: var(--_muted); font-size: 0.82em; }
    main { min-width: 0; outline: none; }
    .inner { max-width: var(--_content-width); margin: 0 auto; padding: var(--_s10) var(--_s8) var(--_s12); }
    .center { display: grid; place-items: center; min-height: 100vh; padding: var(--_s6); }
    .opening { display: grid; justify-items: center; gap: var(--_s3); text-align: center; max-width: 420px; }
    .opening .spinner { width: 28px; height: 28px; border-width: 3px; color: var(--_accent); }
    .opening kc-ghost-loader { margin-bottom: var(--_s2); }
    .center .empty-ghost { justify-self: center; }
    .error-box { display: grid; gap: var(--_s4); justify-items: center; }
    .cheer { position: fixed; inset: 0; z-index: 900; display: grid; place-items: center; background: color-mix(in srgb, var(--_bg) 55%, transparent); backdrop-filter: blur(3px); animation: kc-fade-in .2s ease; }
    .cheer.leaving { opacity: 0; transition: opacity .4s ease; }
    .cheer .card { display: grid; justify-items: center; gap: var(--_s3); padding: var(--_s8) var(--_s10); border-radius: var(--_radius-lg); background: var(--_surface); border: 1px solid var(--_border); box-shadow: var(--_shadow-lg); text-align: center; animation: kc-cheer-in .42s cubic-bezier(.34, 1.56, .64, 1) backwards; }
    .cheer h2 { font-size: 1.3em; margin-top: var(--_s2); }
    .cheer p { color: var(--_muted); }
    @keyframes kc-cheer-in { 0% { opacity: 0; transform: translateY(12px); } 55% { opacity: 1; transform: translateY(-4px); } 100% { opacity: 1; transform: translateY(0); } }
    .opening h1 { font-size: 1.2em; }
    .opening p { color: var(--_muted); }
    .boot { display: grid; place-items: center; min-height: 100vh; }
    .boot .spinner { width: 24px; height: 24px; color: var(--_accent); }

    @media (max-width: 860px) {
      .layout { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto 1fr; }
      .sidebar { position: sticky; z-index: 5; min-width: 0; height: auto; flex-direction: row; flex-wrap: wrap; align-items: center; gap: var(--_s2) var(--_s3); padding: var(--_s3) var(--_s4); border-right: 0; border-bottom: 1px solid var(--_border); }
      .brand { flex: 1; padding: 0; }
      nav { order: 3; flex-basis: 100%; display: flex; gap: var(--_s1); overflow-x: auto; scrollbar-width: none; margin: 0 calc(var(--_s4) * -1); padding: 0 var(--_s4); }
      .group { display: flex; gap: 2px; }
      .group-title { display: none; }
      .nav-link { height: 32px; white-space: nowrap; }
      .user { border-top: 0; padding: 0; }
      .user .who { display: none; }
      .inner { padding: var(--_s6) var(--_s4) var(--_s10); }
    }
  `;

  constructor() {
    super();
    this._info = null;
    this._member = null;
    this._state = 'boot';
    this._pages = new Map();
    this._onHash = () => this.route();
    this._onUnauthorized = () => this.signedOut();
    this._watched = null;
    this.addEventListener('kc-notify', (event) => {
      event.preventDefault();
      showToast(this.shadowRoot, event.detail.message, event.detail.tone);
    });
    const signedIn = (event, hash) => {
      event.preventDefault();
      if (hash) location.hash = hash;
      this._state = 'boot';
      this.load();
    };
    this.addEventListener('kc-signed-in', (event) => signedIn(event, ''));
    this.addEventListener('kc-password-set', (event) => signedIn(event, '#/crews'));
    this.addEventListener('kc-setup-complete', (event) => {
      this._cheer = true;
      signedIn(event, '#/admin/settings/sign_in');
    });
    this.addEventListener('kc-settings-saved', () => this.refreshInfo());
    this.addEventListener('kc-error', (event) => {
      event.preventDefault();
      if (event.detail.status === 401) return this.signedOut();
      showToast(this.shadowRoot, event.detail.message, 'danger');
    });
  }

  resume() {
    window.addEventListener('hashchange', this._onHash);
    this.watchClient();
  }

  pause() {
    window.removeEventListener('hashchange', this._onHash);
    if (this._watched) this._watched.removeEventListener('unauthorized', this._onUnauthorized);
    this._watched = null;
  }

  watchClient() {
    if (this._watched === this.api) return;
    if (this._watched) this._watched.removeEventListener('unauthorized', this._onUnauthorized);
    this._watched = this.api;
    this._watched.addEventListener('unauthorized', this._onUnauthorized);
  }

  async load() {
    this.watchClient();
    try {
      this._info = await this.api.info({ refresh: true });
      this.brand(this._info);
      this.splash();
    } catch {
      this._info = null;
    }
    if (this._info && this._info.setup_required) {
      this._member = null;
      this._state = 'setup';
      this.render();
      this.booted();
      return;
    }
    if (parseRoute(location.hash).name === 'set-password') {
      this._state = 'set-password';
      this.render();
      this.booted();
      return;
    }
    try {
      const me = await this.api.me({ refresh: true });
      this._member = me.member || null;
      this._state = this._member ? 'ready' : 'signed-out';
    } catch (err) {
      this._member = null;
      this._state = err.status === 401 ? 'signed-out' : 'error';
      this._bootError = err;
    }
    this.render();
    this.booted();
  }

  /** The dashboard's boot splash, once per tab, while the mascot is on. */
  splash() {
    if (!mascotOn() || this._splash !== undefined) return;
    try {
      if (sessionStorage.getItem(SPLASH_SEEN)) {
        this._splash = null;
        return;
      }
      sessionStorage.setItem(SPLASH_SEEN, '1');
    } catch {
      // No session storage: play it; a reload plays it again.
    }
    const splash = document.createElement('kc-ghost-splash');
    splash.dataset.keep = '';
    splash.setAttribute('product', product());
    splash.accent = (this._info && this._info.accent_color) || getComputedStyle(this).getPropertyValue('--kc-accent').trim() || '#8e48ff';
    splash.addEventListener('kc-splash-done', () => {
      this._splash = null;
    });
    this._splash = splash;
    this.shadowRoot.append(splash);
  }

  /** The page under the splash is ready; a finished setup also gets its cheer. */
  booted() {
    if (this._splash) this._splash.ready();
    if (this._cheer && this._state === 'ready') {
      this._cheer = false;
      this.cheer();
    }
  }

  /** FirstRunConfetti's "You're all set": the ghost, one burst, and a word on what is next. */
  cheer() {
    if (!mascotOn()) return;
    const confetti = document.createElement('kc-ghost-confetti');
    confetti.setAttribute('size', '72');
    const layer = h(
      'div',
      { class: 'cheer', part: 'cheer', dataset: { keep: '' }, attrs: { role: 'status' } },
      h('div', { class: 'card' }, confetti, h('h2', { text: t('ghosts.all_set') }), h('p', { text: t('ghosts.all_set_body') })),
    );
    const leave = () => {
      if (layer.classList.contains('leaving')) return;
      layer.classList.add('leaving');
      setTimeout(() => layer.remove(), 400);
    };
    layer.addEventListener('click', leave);
    this.shadowRoot.append(layer);
    setTimeout(leave, 3200);
  }

  /** After a settings save: the product name, look and providers may have changed. */
  brandLink() {
    const logoUrl = this._info ? safeHttpUrl(this._info.logo_url, this.api.baseUrl || undefined) : '';
    return h(
      'a',
      { class: 'brand', part: 'brand', href: '#/crews' },
      logoUrl ? h('img', { class: 'logo', part: 'logo', src: logoUrl, alt: '' }) : h('span', { class: 'mark', part: 'logo', attrs: { 'aria-hidden': 'true' } }, mascotOn() ? kiroGhost() : icon('crew', { size: 18 })),
      h('span', { text: product() }),
    );
  }

  async refreshInfo() {
    try {
      this._info = await this.api.info({ refresh: true });
      this.brand(this._info);
      this.shadowRoot.querySelector('.brand')?.replaceWith(this.brandLink());
    } catch {
      // The old look stays until the next load.
    }
  }

  brand(info) {
    setProductName(info.product_name || '');
    applyBranding(info);
    const accent = typeof info.accent_color === 'string' && /^#[0-9a-fA-F]{6}$/.test(info.accent_color) ? info.accent_color : '';
    const hostAccent = getComputedStyle(this).getPropertyValue('--kc-accent').trim();
    if (accent && (!hostAccent || hostAccent === this._appliedAccent)) {
      this.style.setProperty('--kc-accent', accent);
      this._appliedAccent = accent;
    }
  }

  signedOut() {
    if (this._state === 'signed-out') return;
    this._member = null;
    this._state = 'signed-out';
    this._pages.clear();
    this.render();
  }

  async signOut() {
    try {
      await this.api.logout();
    } catch {
      // Signed out locally either way; the cookie expires on its own.
    }
    this.emit('kc-signed-out', {});
    this.signedOut();
  }

  fullscreen(tag, attrs = {}) {
    const el = document.createElement(tag);
    el.setAttribute('fullscreen', '');
    for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
    el.api = this._client;
    return el;
  }

  render() {
    if (this._state === 'setup') {
      document.title = t('setup.title', { product: product() });
      this.paint(this.fullscreen('kc-setup'));
      return;
    }
    if (this._state === 'set-password') {
      document.title = t('password.title');
      this.paint(this.fullscreen('kc-set-password', { token: parseRoute(location.hash).token || '' }));
      return;
    }
    if (this._state === 'boot') {
      this.paint(h('div', { class: 'boot', attrs: { 'aria-busy': 'true', 'aria-label': t('common.loading') } }, h('span', { class: 'boot-ring' })));
      return;
    }
    if (this._state === 'signed-out') {
      document.title = t('signin.title', { product: product() });
      const signIn = document.createElement('kc-sign-in');
      signIn.setAttribute('fullscreen', '');
      signIn.api = this._client;
      signIn.setAttribute('exportparts', 'card: sign-in-card, providers, provider-button, dev-form');
      this.paint(signIn);
      return;
    }
    if (this._state === 'error') {
      this.paint(
        h(
          'div',
          { class: 'center' },
          h(
            'div',
            { class: 'error-box' },
            mascotOn() ? emptyArt(null, 'pose-3') : null,
            h(
              'div',
              { class: 'banner', attrs: { role: 'alert' } },
              icon('alert'),
              h('p', { class: 'grow', text: errorMessage(this._bootError) }),
              button(t('common.retry'), { size: 'sm', onClick: () => this.load() }),
            ),
          ),
        ),
      );
      return;
    }
    this._main = h('main', { part: 'content', attrs: { tabindex: '-1', id: 'main' } });
    this._nav = this.buildNav();
    this.paint(h('div', { class: 'layout', part: 'layout' }, this.buildSidebar(), this._main));
    this.route({ focus: false });
  }

  buildSidebar() {
    const member = this._member;
    const name = member.name || member.email || '';
    return h(
      'aside',
      { class: 'sidebar', part: 'sidebar' },
      this.brandLink(),
      this._nav,
      this.buildSupport(),
      h(
        'div',
        { class: 'user', part: 'user' },
        h('span', { class: 'avatar sm', attrs: { 'aria-hidden': 'true' } }, initials(name)),
        h('div', { class: 'who', attrs: { 'aria-label': t('nav.signed_in_as', { name }) } }, h('span', { text: name }), h('span', { text: member.email || '' })),
        iconButton('logout', t('nav.sign_out'), { onClick: () => this.signOut(), part: 'sign-out' }),
      ),
    );
  }

  buildSupport() {
    const items = [];
    const help = supportUrl(this._info);
    if (help) items.push(h('a', { part: 'support-link', href: help, target: '_blank', rel: 'noopener noreferrer', text: t('nav.support') }));
    if (showPoweredBy(this._info, product(), t('product.default'))) items.push(h('span', { part: 'powered-by', text: t('brand.powered_by') }));
    return items.length ? h('div', { class: 'support', part: 'support' }, items) : null;
  }

  buildNav() {
    const link = (key) =>
      h(
        'a',
        { class: 'nav-link', part: 'nav-link', href: `#/${key}`, dataset: { route: key } },
        icon(PAGES[key].icon),
        h('span', { text: t(PAGES[key].title) }),
      );
    const groups = [h('div', { class: 'group' }, h('div', { class: 'group-title', text: t('nav.workspace') }), link('crews'), link('tokens'))];
    if (this._member.role === 'admin') {
      groups.push(h('div', { class: 'group' }, h('div', { class: 'group-title', text: t('nav.admin') }), link('admin/members'), link('admin/runners'), link('admin/audit'), link('admin/settings')));
    }
    return h('nav', { part: 'nav', attrs: { 'aria-label': t('nav.label') } }, groups);
  }

  page(key) {
    let el = this._pages.get(key);
    if (!el) {
      el = document.createElement(PAGES[key].tag);
      el.api = this._client;
      this._pages.set(key, el);
    } else if (key !== 'admin/settings') {
      // Settings keeps its unsaved edits while the admin moves between sections.
      el.load();
    }
    return el;
  }

  route({ focus = true } = {}) {
    const route = parseRoute(location.hash);
    if (route.name === 'set-password' && this._state !== 'set-password') {
      this._state = 'set-password';
      this.render();
      return;
    }
    if (this._state === 'set-password' && route.name !== 'set-password') {
      this._state = 'boot';
      this.load();
      return;
    }
    if (this._state !== 'ready' || !this._main) return;
    if (route.name === 'open') return this.openRoute(route);
    const known = PAGES[route.name];
    const allowed = known && (!known.admin || this._member.role === 'admin');
    for (const node of this._nav.querySelectorAll('.nav-link')) {
      if (node.dataset.route === route.name && allowed) node.setAttribute('aria-current', 'page');
      else node.removeAttribute('aria-current');
    }
    let content;
    if (!known) {
      content = h('div', { class: 'empty' }, emptyArt(icon('info', { size: 24 }), 'pose-5'), h('h1', { text: t('notfound.title') }), h('p', { text: t('notfound.body') }), h('a', { class: 'btn', href: '#/crews', text: t('open.back') }));
    } else if (!allowed) {
      content = h('div', { class: 'banner', attrs: { role: 'alert' } }, icon('lock'), h('p', { class: 'grow', text: t('admin.forbidden') }));
    } else {
      content = this.page(route.name);
      if (route.name === 'admin/settings') content.setAttribute('section', route.section || '');
    }
    document.title = `${known ? t(known.title) : t('notfound.title')} · ${product()}`;
    this._main.replaceChildren(h('div', { class: 'inner', part: 'page' }, content));
    if (focus) this._main.focus({ preventScroll: false });
    this.emit('kc-route', { route: route.name });
  }

  async openRoute(route) {
    const status = h('p', { text: t('open.starting') });
    const title = h('h1', { text: t('open.title_generic') });
    const waiting = mascotOn() ? h('kc-ghost-loader', { attrs: { size: '22' } }) : h('span', { class: 'spinner', attrs: { 'aria-hidden': 'true' } });
    const box = h('div', { class: 'opening', part: 'opening', attrs: { role: 'status' } }, waiting, title, status);
    this._main.replaceChildren(h('div', { class: 'center' }, box));
    for (const node of this._nav.querySelectorAll('.nav-link')) node.removeAttribute('aria-current');
    this.emit('kc-route', { route: 'open', crew_id: route.id, path: route.path });
    try {
      const crew = await this.api.getCrew(route.id).catch(() => ({ id: route.id, name: '' }));
      if (crew.name) title.textContent = t('open.title', { name: crew.name });
      document.title = `${crew.name || route.id} · ${product()}`;
      await openCrew(this, { ...crew, id: route.id }, { path: route.path, sameTab: true });
    } catch (err) {
      box.setAttribute('role', 'alert');
      box.replaceChildren(
        emptyArt(icon('alert', { size: 24 }), 'pose-3'),
        h('h1', { text: t('open.failed') }),
        h('p', { text: errorMessage(err) }),
        h('a', { class: 'btn primary', href: '#/crews', text: t('open.back') }),
      );
    }
  }
}
