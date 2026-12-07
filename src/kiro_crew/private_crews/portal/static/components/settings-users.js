// <kc-settings-users>: the people who sign in with a username and password on
// this server, and below them every member from any provider. Creating an
// account or resetting its password gives the admin a one-time link to hand
// over; the server never chooses or shows a password. Fires
// `kc-account-created` and `kc-account-reset` (with the account, never a link).

import { KcElement, button, confirmDialog, copyText, errorMessage, h, iconButton, initials, modal, timeEl, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';
import { copyLine, field, settingsStyles } from './settings-common.js';

const USERNAME_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;

export class KcSettingsUsers extends KcElement {
  static styles = `${settingsStyles}
    .who { display: flex; align-items: center; gap: var(--_s3); min-width: 200px; }
    .who > div { display: grid; min-width: 0; }
    tr.disabled .who { opacity: .55; }
    .members-head { margin-top: var(--_s8); }
    td.when, td.actions { white-space: nowrap; }
    td.actions { text-align: right; }
  `;

  constructor() {
    super();
    this._data = null;
    this._error = null;
  }

  async load() {
    try {
      this._data = await this.api.listAccounts();
      this._error = null;
    } catch (err) {
      this._error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this.render();
  }

  render() {
    const head = h(
      'header',
      { class: 'section-head', part: 'section-header' },
      h('div', null, h('h2', { part: 'title', text: t('settings.users.title') }), h('p', { part: 'subtitle', text: t('settings.users.body') })),
      button(t('settings.users.new'), { kind: 'primary', iconName: 'plus', part: 'create-button', onClick: () => this.create(), attrs: { 'data-focus-key': 'create' } }),
    );
    let body;
    if (this._error && !this._data) {
      body = h('div', { class: 'banner', attrs: { role: 'alert' } }, icon('alert'), h('p', { class: 'grow', text: errorMessage(this._error) }), button(t('common.retry'), { size: 'sm', onClick: () => this.load() }));
    } else if (!this._data) {
      body = h('div', { class: 'skeleton block', attrs: { 'aria-busy': 'true' } });
    } else {
      body = [this._data.local_login ? null : h('div', { class: 'banner warn' }, icon('info'), h('p', { class: 'grow', text: t('settings.users.local_off') })), this.table()];
    }
    if (!this._members) {
      this._members = document.createElement('kc-admin-members');
      this._members.setAttribute('no-header', '');
      this._members.api = this._client;
    }
    this.paint(
      head,
      body,
      h('header', { class: 'section-head members-head' }, h('div', null, h('h2', { text: t('settings.users.members_title') }), h('p', { text: t('settings.users.members_body') }))),
      h('div', { part: 'members' }, this._members),
    );
  }

  table() {
    const accounts = this._data.accounts || [];
    if (!accounts.length) {
      return h('div', { class: 'panel empty', part: 'empty' }, emptyArt(icon('user', { size: 24 }), 'pose-7'), h('h3', { text: t('settings.users.empty_title') }), h('p', { text: t('settings.users.empty_body') }));
    }
    const cols = ['settings.users.col_user', 'settings.users.col_role', 'settings.users.col_password'];
    return h(
      'div',
      { class: 'panel table-wrap', part: 'table' },
      h(
        'table',
        null,
        h('thead', null, h('tr', null, cols.map((key) => h('th', { attrs: { scope: 'col' }, text: t(key) })), h('th', { attrs: { scope: 'col' } }, h('span', { class: 'sr-only', text: t('common.more_actions') })))),
        h('tbody', null, accounts.map((account) => this.row(account))),
      ),
    );
  }

  row(account) {
    const member = account.member || {};
    const name = member.name || account.username;
    const disabled = member.status === 'disabled';
    const named = { name: account.username };
    const reset = iconButton('key', t('settings.users.reset_named', named), { part: 'reset-button', attrs: { 'data-focus-key': `reset-${account.member_id}` } });
    reset.addEventListener('click', () => this.reset(account, reset));
    const toggle = iconButton(disabled ? 'check' : 'lock', t(disabled ? 'settings.users.enable_named' : 'settings.users.disable_named', named), { attrs: { 'data-focus-key': `status-${account.member_id}` } });
    toggle.addEventListener('click', () => this.toggle(account, toggle));
    return h(
      'tr',
      { class: disabled && 'disabled', part: 'row' },
      h('td', null, h('div', { class: 'who' }, h('span', { class: 'avatar sm', attrs: { 'aria-hidden': 'true' } }, initials(name)), h('div', null, h('span', { class: 'cell-main', text: name }), h('span', { class: 'cell-sub mono', text: account.username }), account.email ? h('span', { class: 'cell-sub', text: account.email }) : null))),
      h(
        'td',
        { class: 'when' },
        h('span', { class: ['pill', member.role === 'admin' ? 'tone-accent' : 'outline'], text: t(`members.role.${member.role === 'admin' ? 'admin' : 'member'}`) }),
        disabled ? [' ', h('span', { class: 'pill tone-danger' }, h('span', { class: 'dot' }), h('span', { text: t('members.status.disabled') }))] : null,
      ),
      h('td', null, account.has_password ? h('span', { class: 'pill tone-ok' }, h('span', { class: 'dot' }), h('span', { text: t('settings.users.password_set') })) : h('span', { class: 'pill tone-warn' }, h('span', { class: 'dot' }), h('span', { text: t('settings.users.password_pending') }))),
      h('td', { class: 'actions' }, reset, toggle),
    );
  }

  showLink(title, body, answer) {
    const done = button(t('tokens.done'), { kind: 'primary' });
    const handle = modal(this.shadowRoot, {
      title,
      subtitle: body,
      body: [
        copyLine(answer.link, t('common.copy'), (text) => copyText(text).then((ok) => this.notify(ok ? t('common.copied') : t('error.generic'), ok ? 'ok' : 'danger'))),
        h('p', { class: 'hint' }, t('settings.users.link_expires'), ' ', timeEl(answer.expires_at)),
      ],
      footer: [done],
      part: 'link-dialog',
    });
    done.addEventListener('click', () => handle.close());
    done.focus();
  }

  create() {
    const draft = { role: 'member' };
    const input = (key, attrs = {}) => h('input', { class: 'input', attrs: { spellcheck: 'false', autocomplete: 'off', ...attrs }, on: { input: (event) => { draft[key] = event.target.value.trim(); } } });
    const role = h('select', { class: 'select', on: { change: (event) => { draft.role = event.target.value; } } }, ['member', 'admin'].map((value) => h('option', { value, text: t(`members.role.${value}`) })));
    const submit = button(t('settings.users.create'), { kind: 'primary', type: 'submit' });
    const cancel = button(t('common.cancel'));
    const handle = modal(this.shadowRoot, {
      title: t('settings.users.new_title'),
      subtitle: t('settings.users.new_body'),
      body: [
        field(t('settings.users.username'), input('username', { autofocus: true, placeholder: 'ada' }), { hint: t('settings.users.username_hint') }),
        field(t('settings.users.name'), input('name', { placeholder: 'Ada Lovelace' })),
        field(t('settings.users.email'), input('email', { type: 'email', placeholder: 'ada@example.com' }), { hint: t('settings.users.email_hint') }),
        field(t('settings.users.role'), role),
      ],
      footer: [cancel, submit],
      part: 'create-dialog',
      onSubmit: async () => {
        draft.username = (draft.username || '').toLowerCase();
        if (!USERNAME_RE.test(draft.username)) {
          this.fail({ status: 400, message: t('settings.users.username_hint') }, 'create');
          return;
        }
        const body = Object.fromEntries(Object.entries(draft).filter(([, value]) => value));
        if (!this.emit('kc-account-create', { account: body }, { cancelable: true })) return;
        try {
          const answer = await withBusy(submit, this.api.createAccount(body));
          handle.close();
          this.emit('kc-account-created', { account: answer.account });
          await this.load();
          this.showLink(t('settings.users.created_title', { name: answer.account.username }), t('settings.users.created_body'), answer);
          if (this._members) this._members.load();
        } catch (err) {
          this.fail(err, 'create');
        }
      },
    });
    cancel.addEventListener('click', () => handle.close());
  }

  async reset(account, control) {
    const sure = await confirmDialog(this.shadowRoot, { title: t('settings.users.reset_title', { name: account.username }), body: t('settings.users.reset_body'), confirmLabel: t('settings.users.reset'), danger: true });
    if (!sure) return;
    try {
      const answer = await withBusy(control, this.api.resetAccount(account.member_id));
      this.emit('kc-account-reset', { account });
      await this.load();
      this.showLink(t('settings.users.reset_done_title', { name: account.username }), t('settings.users.reset_done_body'), answer);
    } catch (err) {
      this.fail(err, 'reset');
    }
  }

  async toggle(account, control) {
    const member = account.member || {};
    const disabling = member.status !== 'disabled';
    if (disabling) {
      const sure = await confirmDialog(this.shadowRoot, { title: t('members.disable_title', { name: account.username }), body: t('members.disable_body'), confirmLabel: t('members.disable'), danger: true });
      if (!sure) return;
    }
    try {
      await withBusy(control, this.api.updateMember(account.member_id, { status: disabling ? 'disabled' : 'active' }));
      this.notify(t('members.updated', { name: account.username }));
      await this.load();
      if (this._members) this._members.load();
    } catch (err) {
      this.fail(err, 'status');
    }
  }
}
