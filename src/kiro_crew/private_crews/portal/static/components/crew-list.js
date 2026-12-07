// <kc-crew-list>: the caller's Crews and the Crews shared with them, as cards,
// with a filter box and the "New Crew" action. It polls while a Crew is
// changing state and stops while the page is hidden.
//
// Attributes: `filter` (`all` | `mine` | `shared`), `no-header`, `no-create`,
// `poll` (seconds between refreshes when nothing is changing; 0 turns polling off).

import { KcElement, button, errorMessage, h } from './base.js';
import { TRANSITIONAL } from './status.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt, riseIn } from './ghost-art.js';

const BUSY_POLL_MS = 3000;
const DEFAULT_IDLE_POLL_S = 30;

export class KcCrewList extends KcElement {
  static styles = `
    .toolbar { display: flex; gap: var(--_s3); align-items: center; margin-bottom: var(--_s5); flex-wrap: wrap; }
    .toolbar .search { flex: 1; min-width: 200px; max-width: 360px; }
    .toolbar .count { color: var(--_muted); font-size: 0.9em; margin-left: auto; }
    section + section { margin-top: var(--_s10); }
    .section-head { display: flex; align-items: baseline; gap: var(--_s2); margin-bottom: var(--_s3); }
    .section-head h2 { font-size: 0.95em; font-weight: 600; }
    .section-head .n { color: var(--_muted); font-size: 0.85em; font-variant-numeric: tabular-nums; }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr)); gap: var(--_s4); }
    .placeholder { height: 212px; border-radius: var(--_radius-lg); }
    .quiet { padding: var(--_s6); border: 1px dashed var(--_border-strong); border-radius: var(--_radius-lg); color: var(--_muted); text-align: center; }
    .empty.panel { border-style: dashed; box-shadow: none; }
  `;

  static get observedAttributes() {
    return ['filter', 'poll', 'no-create'];
  }

  constructor() {
    super();
    this._crews = null;
    this._error = null;
    this._query = '';
    this._cards = new Map();
    this._timer = 0;
    this._loading = null;
    this._onVisibility = () => {
      if (document.visibilityState === 'visible') this.load();
      else clearTimeout(this._timer);
    };
    this.shadowRoot.addEventListener('kc-crew-changed', (event) => this.adopt(event.detail.crew));
    this.shadowRoot.addEventListener('kc-crew-deleted', (event) => this.drop(event.detail.crew));
    this.shadowRoot.addEventListener('kc-crew-created', (event) => {
      const crew = event.detail.crew;
      if (crew && crew.id) this.adopt({ access: 'owner', ...crew });
      this.load();
    });
    this.shadowRoot.addEventListener('kc-share-added', () => this.schedule(500));
    this.shadowRoot.addEventListener('kc-share-removed', () => this.schedule(500));
  }

  attributeChangedCallback() {
    if (!this._started) return;
    this._sections = null;
    this.render();
  }

  get crews() {
    return this._crews ? [...this._crews] : [];
  }

  resume() {
    document.addEventListener('visibilitychange', this._onVisibility);
    if (this._started && this._crews) this.schedule();
  }

  pause() {
    document.removeEventListener('visibilitychange', this._onVisibility);
    clearTimeout(this._timer);
  }

  /** Fetch the Crews now; overlapping calls share one request. */
  async load() {
    if (this._loading) return this._loading;
    clearTimeout(this._timer);
    this._loading = (async () => {
      try {
        this._crews = await this.api.listCrews();
        this._error = null;
        this.emit('kc-crews-loaded', { crews: this.crews });
      } catch (err) {
        this._error = err;
        if (err.status === 401) this.fail(err, 'load');
      } finally {
        this._loading = null;
      }
      this.render();
      this.schedule();
    })();
    return this._loading;
  }

  schedule(delay) {
    clearTimeout(this._timer);
    if (!this.isConnected || document.visibilityState === 'hidden') return;
    const idle = this.hasAttribute('poll') ? Number(this.getAttribute('poll')) : DEFAULT_IDLE_POLL_S;
    const busy = (this._crews || []).some((crew) => TRANSITIONAL.has(crew.state) || crew.restarting || (crew.state === 'running' && !crew.connected));
    let wait = delay ?? (busy ? BUSY_POLL_MS : idle * 1000);
    if (delay === undefined && !busy && !(idle > 0)) return;
    if (!Number.isFinite(wait) || wait < 500) wait = 500;
    this._timer = setTimeout(() => this.load(), wait);
  }

  adopt(crew) {
    if (!crew || !crew.id || !this._crews) return;
    const index = this._crews.findIndex((existing) => existing.id === crew.id);
    if (index >= 0) this._crews[index] = { ...this._crews[index], ...crew };
    else this._crews.unshift(crew);
    this.render();
    this.schedule();
  }

  drop(crew) {
    if (!crew || !this._crews) return;
    this._crews = this._crews.filter((existing) => existing.id !== crew.id);
    this._cards.delete(crew.id);
    this.render();
  }

  /** Open the "New Crew" dialog (unless a host takes `kc-crew-create-request`). */
  create() {
    if (!this.emit('kc-crew-create-request', {}, { cancelable: true })) return;
    let creator = this.shadowRoot.querySelector('kc-crew-create');
    if (!creator) {
      creator = document.createElement('kc-crew-create');
      creator.dataset.keep = '';
      creator.api = this._client;
      this.shadowRoot.append(creator);
    }
    creator.show();
  }

  card(crew) {
    let card = this._cards.get(crew.id);
    if (!card) {
      card = document.createElement('kc-crew-card');
      card.api = this._client;
      card.setAttribute('exportparts', 'card, name, meta, avatar, status, pill, state, connected, actions, open-button, start-button, stop-button, share-button, menu-button, facts, state-detail');
      this._cards.set(crew.id, card);
      // A card arrives the way a dashboard Settings card does: up and in, a beat after the one before.
      riseIn(card, this._cards.size - 1);
    }
    // Only a changed Crew re-renders, so a poll never steals focus or closes a menu.
    if (!card.crew || JSON.stringify(card.crew) !== JSON.stringify(crew)) card.crew = crew;
    return card;
  }

  render() {
    const header = h(
      'header',
      { class: 'page-head', part: 'header' },
      h('div', null, h('h1', { part: 'title', text: t('crews.title') }), h('p', { part: 'subtitle', text: t('crews.subtitle') })),
      this.hasAttribute('no-create') ? null : h('div', { class: 'actions' }, button(t('crews.new'), { kind: 'primary', iconName: 'plus', part: 'create-button', onClick: () => this.create(), attrs: { 'data-focus-key': 'create' } })),
    );

    if (this._crews === null && !this._error) {
      this.paint(
        header,
        h('div', { class: 'grid', attrs: { 'aria-busy': 'true', 'aria-label': t('common.loading') } }, [0, 1, 2].map(() => h('div', { class: 'skeleton placeholder' }))),
      );
      return;
    }
    if (this._crews === null) {
      this.paint(
        header,
        h(
          'div',
          { class: 'banner', part: 'error', attrs: { role: 'alert' } },
          icon('alert'),
          h('div', { class: 'grow' }, h('strong', { text: t('crews.load_failed') }), h('p', { class: 'muted', text: errorMessage(this._error) })),
          button(t('common.retry'), { size: 'sm', onClick: () => this.load() }),
        ),
      );
      return;
    }

    if (!this._crews.length) {
      this.paint(
        header,
        h(
          'div',
          { class: 'panel empty', part: 'empty' },
          emptyArt(icon('crew', { size: 26 }), 'pose-1'),
          h('h2', { text: t('crews.empty_title') }),
          h('p', { text: t('crews.empty_body') }),
          this.hasAttribute('no-create') ? null : button(t('crews.new'), { kind: 'primary', iconName: 'plus', onClick: () => this.create(), attrs: { 'data-focus-key': 'create-empty' } }),
        ),
      );
      return;
    }

    // A refresh of a list already on screen updates it in place, so no card is
    // taken out of the document (that would close any dialog a card holds open).
    if (this._sections && this._sections.isConnected && this._headerFor === this.hasAttribute('no-create')) {
      this.renderSections();
      return;
    }
    this._headerFor = this.hasAttribute('no-create');
    this._layout = '';
    if (!this._search) {
      this._search = h('input', {
        class: 'input',
        part: 'input filter',
        type: 'search',
        attrs: { placeholder: t('crews.filter'), 'aria-label': t('crews.filter'), 'data-focus-key': 'filter' },
        on: {
          input: (event) => {
            this._query = event.target.value;
            this.renderSections();
          },
        },
      });
    }
    this._sections = h('div', { part: 'sections' });
    this.renderSections();
    this.paint(header, h('div', { class: 'toolbar', part: 'toolbar' }, h('label', { class: 'search' }, icon('search'), this._search)), this._sections);
  }

  renderSections() {
    const filter = this.getAttribute('filter') || 'all';
    const query = this._query.trim().toLowerCase();
    const matches = (crew) =>
      !query || [crew.name, crew.owner && crew.owner.name, crew.owner && crew.owner.email, crew.state].some((text) => (text || '').toLowerCase().includes(query));
    const order = (a, b) => (b.last_activity_at || b.updated_at || 0) - (a.last_activity_at || a.updated_at || 0) || String(a.name).localeCompare(String(b.name));
    const mine = this._crews.filter((crew) => crew.access === 'owner').sort(order);
    const shared = this._crews.filter((crew) => crew.access !== 'owner').sort(order);

    const section = (key, title, crews, emptyText) => {
      const visible = crews.filter(matches);
      return h(
        'section',
        { part: `section section-${key}`, attrs: { 'aria-label': title } },
        h('div', { class: 'section-head' }, h('h2', { text: title }), h('span', { class: 'n', text: String(visible.length) })),
        visible.length
          ? h('div', { class: 'grid', part: 'grid' }, visible.map((crew) => this.card(crew)))
          : h('p', { class: 'quiet', text: query ? t('crews.no_match', { query: this._query.trim() }) : emptyText }),
      );
    };
    const visibleIds = (crews) => crews.filter(matches).map((crew) => crew.id).join(',');
    const layout = [filter, query, visibleIds(mine), visibleIds(shared)].join('|');
    if (layout === this._layout) {
      for (const crew of this._crews) if (this._cards.has(crew.id)) this.card(crew);
      return;
    }
    this._layout = layout;
    const sections = [];
    if (filter !== 'shared') sections.push(section('mine', t('crews.mine'), mine, t('crews.empty_body')));
    if (filter !== 'mine' && (shared.length || filter === 'shared')) sections.push(section('shared', t('crews.shared'), shared, t('crews.shared_empty')));
    this._sections.replaceChildren(...sections);
  }
}
