// <kc-audit-log>: the server's audit log, newest first, a page at a time.
// Attributes: `limit` (rows per page, default 50), `no-header`.

import { KcElement, absoluteTime, button, errorMessage, h, timeEl } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';

const DEFAULT_LIMIT = 50;

function detailText(detail) {
  if (!detail || typeof detail !== 'object') return detail ? String(detail) : '';
  return Object.entries(detail)
    .map(([key, value]) => `${key}=${typeof value === 'object' ? JSON.stringify(value) : value}`)
    .join('  ');
}

export class KcAuditLog extends KcElement {
  static styles = `
    .action { font-family: var(--_font-mono); font-size: 0.86em; color: var(--_fg-strong); background: var(--_surface-2); border: 1px solid var(--_border); border-radius: var(--_radius-sm); padding: 1px 6px; white-space: nowrap; }
    .detail { font-family: var(--_font-mono); font-size: 0.82em; color: var(--_muted); max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .target { font-family: var(--_font-mono); font-size: 0.86em; overflow-wrap: anywhere; }
    td.time { white-space: nowrap; color: var(--_muted); }
    .more { display: flex; justify-content: center; padding: var(--_s4); border-top: 1px solid var(--_border); }
    .end { color: var(--_muted); font-size: 0.88em; }
    .skeleton.row { height: 40px; margin: var(--_s2) var(--_s4); }
  `;

  constructor() {
    super();
    this._entries = null;
    this._next = null;
    this._error = null;
    this._loadingMore = false;
  }

  get limit() {
    const value = Number(this.getAttribute('limit'));
    return value > 0 ? value : DEFAULT_LIMIT;
  }

  async load() {
    try {
      const page = await this.api.audit({ limit: this.limit });
      this._entries = page.entries;
      this._next = page.next_before;
      this._error = null;
    } catch (err) {
      this._error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this.render();
  }

  async more(trigger) {
    if (this._next === null || this._next === undefined || this._loadingMore) return;
    this._loadingMore = true;
    trigger.disabled = true;
    try {
      const page = await this.api.audit({ before: this._next, limit: this.limit });
      this._entries = [...this._entries, ...page.entries];
      this._next = page.next_before;
    } catch (err) {
      this.fail(err, 'load');
    } finally {
      this._loadingMore = false;
    }
    this.render();
  }

  render() {
    const header = h(
      'header',
      { class: 'page-head', part: 'header' },
      h('div', null, h('h1', { part: 'title', text: t('audit.title') }), h('p', { part: 'subtitle', text: t('audit.subtitle') })),
      h('div', { class: 'actions' }, button(t('common.refresh'), { iconName: 'refresh', part: 'refresh-button', onClick: () => this.load(), attrs: { 'data-focus-key': 'refresh' } })),
    );
    if (this._error && !this._entries) {
      const forbidden = this._error.status === 403;
      this.paint(
        header,
        h(
          'div',
          { class: 'banner', part: 'error', attrs: { role: 'alert' } },
          icon(forbidden ? 'lock' : 'alert'),
          h('p', { class: 'grow', text: forbidden ? t('admin.forbidden') : errorMessage(this._error) }),
          forbidden ? null : button(t('common.retry'), { size: 'sm', onClick: () => this.load() }),
        ),
      );
      return;
    }
    if (!this._entries) {
      this.paint(header, h('div', { class: 'panel', attrs: { 'aria-busy': 'true' } }, [0, 1, 2, 3, 4].map(() => h('div', { class: 'skeleton row' }))));
      return;
    }
    if (!this._entries.length) {
      this.paint(header, h('div', { class: 'panel empty', part: 'empty' }, emptyArt(icon('scroll', { size: 24 }), 'pose-3'), h('p', { text: t('audit.empty') })));
      return;
    }
    const hasMore = this._next !== null && this._next !== undefined;
    const moreButton = button(t('common.load_more'), { size: 'sm', part: 'more-button', attrs: { 'data-focus-key': 'more' } });
    moreButton.addEventListener('click', () => this.more(moreButton));
    this.paint(
      header,
      h(
        'div',
        { class: 'panel', part: 'table' },
        h(
          'div',
          { class: 'table-wrap' },
          h(
            'table',
            null,
            h('thead', null, h('tr', null, ['audit.col_time', 'audit.col_actor', 'audit.col_action', 'audit.col_target', 'audit.col_detail'].map((key) => h('th', { attrs: { scope: 'col' }, text: t(key) })))),
            h(
              'tbody',
              null,
              this._entries.map((entry) => {
                const detail = detailText(entry.detail);
                const actor = entry.actor_name || entry.actor || '';
                return h(
                  'tr',
                  { part: 'row', dataset: { id: String(entry.id ?? '') } },
                  h('td', { class: 'time', title: absoluteTime(entry.at) }, timeEl(entry.at)),
                  h('td', null, h('span', { class: 'cell-main', text: actor }), entry.actor_name && entry.actor ? h('div', { class: 'cell-sub mono', text: entry.actor }) : null),
                  h('td', null, h('span', { class: 'action', text: entry.action || '' })),
                  h('td', { class: 'target', text: entry.target || '' }),
                  h('td', null, h('div', { class: 'detail', title: detail, text: detail })),
                );
              }),
            ),
          ),
        ),
        h('div', { class: 'more' }, hasMore ? moreButton : h('span', { class: 'end', text: t('audit.end') })),
      ),
    );
  }
}
