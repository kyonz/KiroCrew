// <kc-token-list>: the caller's keys page: their own Kiro API key (<kc-kiro-key>,
// left out with the `no-kiro-key` attribute) and their API tokens. Creating a
// token shows its secret once; revoking asks first. Fires `kc-token-create` /
// `kc-token-revoke` (cancelable), `kc-token-created` (with the token, never the
// secret) and `kc-token-revoked`. Attributes: `no-header`, `no-kiro-key`.

import { KcElement, button, confirmDialog, copyText, errorMessage, h, iconButton, modal, timeEl, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';

export class KcTokenList extends KcElement {
  static styles = `
    .name { display: flex; align-items: center; gap: var(--_s3); }
    .key-icon { display: grid; place-items: center; width: 30px; height: 30px; border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px solid var(--_border); color: var(--_muted); flex: none; }
    .secret-warning { display: flex; gap: var(--_s2); align-items: center; color: var(--_warn); font-size: 0.9em; font-weight: 500; }
    .skeleton.row { height: 52px; margin: var(--_s2) var(--_s4); }
    .stack { display: grid; gap: var(--_s6); }
    .sub-head { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--_s4); flex-wrap: wrap; margin-bottom: var(--_s3); }
    .sub-head h2 { font-size: 1.05em; }
    .sub-head p { color: var(--_muted); font-size: 0.9em; margin-top: 2px; max-width: 64ch; }
  `;

  constructor() {
    super();
    this._tokens = null;
    this._error = null;
  }

  async load() {
    try {
      this._tokens = await this.api.listTokens();
      this._error = null;
    } catch (err) {
      this._error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this.render();
  }

  render() {
    const header = h(
      'header',
      { class: 'page-head', part: 'header' },
      h('div', null, h('h1', { part: 'title', text: t('tokens.title') }), h('p', { part: 'subtitle', text: this.hasAttribute('no-kiro-key') ? t('tokens.subtitle') : t('tokens.page_subtitle') })),
      h('div', { class: 'actions' }, button(t('tokens.new'), { kind: 'primary', iconName: 'plus', part: 'create-button', onClick: () => this.create(), attrs: { 'data-focus-key': 'create' } })),
    );
    let content;
    if (this._error && !this._tokens) {
      content = h(
        'div',
        { class: 'banner', part: 'error', attrs: { role: 'alert' } },
        icon('alert'),
        h('p', { class: 'grow', text: errorMessage(this._error) }),
        button(t('common.retry'), { size: 'sm', onClick: () => this.load() }),
      );
    } else if (!this._tokens) {
      content = h('div', { class: 'panel', attrs: { 'aria-busy': 'true' } }, [0, 1, 2].map(() => h('div', { class: 'skeleton row' })));
    } else if (!this._tokens.length) {
      content = h(
        'div',
        { class: 'panel empty', part: 'empty' },
        emptyArt(icon('key', { size: 24 }), 'pose-4'),
        h('h2', { text: t('tokens.empty_title') }),
        h('p', { text: t('tokens.empty_body') }),
        button(t('tokens.new'), { kind: 'primary', iconName: 'plus', onClick: () => this.create(), attrs: { 'data-focus-key': 'create-empty' } }),
      );
    } else {
      content = h(
        'div',
        { class: 'panel table-wrap', part: 'table' },
        h(
          'table',
          null,
          h(
            'thead',
            null,
            h(
              'tr',
              null,
              h('th', { attrs: { scope: 'col' }, text: t('tokens.col_name') }),
              h('th', { attrs: { scope: 'col' }, text: t('tokens.col_created') }),
              h('th', { attrs: { scope: 'col' }, text: t('tokens.col_last_used') }),
              h('th', { attrs: { scope: 'col' }, text: t('tokens.col_expires') }),
              h('th', { attrs: { scope: 'col' } }, h('span', { class: 'sr-only', text: t('common.more_actions') })),
            ),
          ),
          h(
            'tbody',
            null,
            this._tokens.map((token) =>
              h(
                'tr',
                { part: 'row', dataset: { id: token.id } },
                h('td', null, h('div', { class: 'name' }, h('span', { class: 'key-icon', attrs: { 'aria-hidden': 'true' } }, icon('key')), h('span', { class: 'cell-main', text: token.name || token.id }))),
                h('td', null, timeEl(token.created_at)),
                h('td', null, timeEl(token.last_used_at, t('common.never'))),
                h('td', null, timeEl(token.expires_at, t('common.never'))),
                h(
                  'td',
                  { class: 'actions' },
                  button(t('tokens.revoke'), { size: 'sm', kind: 'ghost', iconName: 'trash', part: 'revoke-button', onClick: () => this.revoke(token), attrs: { 'aria-label': `${t('tokens.revoke')} ${token.name || ''}`, 'data-focus-key': `revoke-${token.id}` } }),
                ),
              ),
            ),
          ),
        ),
      );
    }
    if (this.hasAttribute('no-kiro-key')) {
      this.paint(header, content);
      return;
    }
    if (!this._kiroKey) {
      // One element for the page's life, so a re-render does not fetch it again.
      this._kiroKey = document.createElement('kc-kiro-key');
      this._kiroKey.api = this._client;
      this._kiroKey.setAttribute('part', 'kiro-key');
    }
    const tokensHead = h('div', { class: 'sub-head' }, h('div', null, h('h2', { text: t('tokens.section_title') }), h('p', { text: t('tokens.subtitle') })));
    this.paint(header, h('div', { class: 'stack' }, this._kiroKey, h('div', null, tokensHead, content)));
  }

  create() {
    const input = h('input', { class: 'input', part: 'input', attrs: { autofocus: true, required: true, maxlength: '80', autocomplete: 'off', placeholder: t('tokens.name_placeholder') } });
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' }, hidden: true });
    const submit = button(t('tokens.create'), { kind: 'primary', type: 'submit', part: 'submit-button' });
    const cancel = button(t('common.cancel'), { part: 'cancel-button' });
    const handle = modal(this.shadowRoot, {
      title: t('tokens.new'),
      body: [h('label', { class: 'field' }, h('span', { class: 'label', text: t('tokens.name') }), input), error],
      footer: [cancel, submit],
      part: 'dialog token-dialog',
      onSubmit: async () => {
        const name = input.value.trim();
        if (!name) {
          input.setAttribute('aria-invalid', 'true');
          error.textContent = t('tokens.name_required');
          error.hidden = false;
          input.focus();
          return;
        }
        if (!this.emit('kc-token-create', { name }, { cancelable: true })) return handle.close();
        try {
          const answer = await withBusy(submit, this.api.createToken(name));
          handle.close();
          this.emit('kc-token-created', { token: answer.token });
          this.revealSecret(answer.secret || '');
          this.load();
        } catch (err) {
          error.textContent = errorMessage(err);
          error.hidden = false;
        }
      },
    });
    cancel.addEventListener('click', () => handle.close());
  }

  revealSecret(secret) {
    const copy = iconButton('copy', t('common.copy'), { part: 'copy-button' });
    copy.addEventListener('click', async () => {
      if (await copyText(secret)) {
        copy.replaceChildren(icon('check'));
        this.notify(t('common.copied'));
      }
    });
    const done = button(t('tokens.done'), { kind: 'primary', part: 'done-button' });
    const handle = modal(this.shadowRoot, {
      title: t('tokens.created_title'),
      body: [
        h('div', { class: 'code', part: 'secret' }, h('pre', { text: secret }), copy),
        h('p', { class: 'secret-warning' }, icon('alert'), h('span', { text: t('tokens.created_body') })),
      ],
      footer: [done],
      part: 'dialog secret-dialog',
    });
    done.addEventListener('click', () => handle.close());
    copy.focus();
  }

  async revoke(token) {
    const name = token.name || token.id;
    const sure = await confirmDialog(this.shadowRoot, { title: t('tokens.revoke_title', { name }), body: t('tokens.revoke_body'), confirmLabel: t('tokens.revoke'), danger: true });
    if (!sure || !this.emit('kc-token-revoke', { token }, { cancelable: true })) return;
    try {
      await this.api.revokeToken(token.id);
      this._tokens = (this._tokens || []).filter((existing) => existing.id !== token.id);
      this.render();
      this.notify(t('tokens.revoked', { name }));
      this.emit('kc-token-revoked', { token });
    } catch (err) {
      this.fail(err, 'revoke');
    }
  }
}
