// <kc-admin-members>: every member, with their role and status, for an admin.
// Fires `kc-member-update` (cancelable, before the change) and
// `kc-member-updated`. Attribute: `no-header`.

import { KcElement, button, confirmDialog, errorMessage, h, initials, timeEl } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';

const MAX_GROUP_CHIPS = 3;

export class KcAdminMembers extends KcElement {
  static styles = `
    .toolbar { display: flex; gap: var(--_s3); align-items: center; margin-bottom: var(--_s4); }
    .toolbar .search { flex: 1; max-width: 360px; }
    .who { display: flex; align-items: center; gap: var(--_s3); min-width: 220px; }
    .who > div { min-width: 0; display: grid; }
    .you { margin-left: 6px; }
    tr.disabled .who, tr.disabled .chips { opacity: .55; }
    .skeleton.row { height: 52px; margin: var(--_s2) var(--_s4); }
  `;

  constructor() {
    super();
    this._members = null;
    this._error = null;
    this._query = '';
    this._me = null;
  }

  async load() {
    try {
      const [members, me] = await Promise.all([this.api.listMembers(), this.api.me().catch(() => null)]);
      this._members = members;
      this._me = me && me.member ? me.member : null;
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
      h('div', null, h('h1', { part: 'title', text: t('members.title') }), h('p', { part: 'subtitle', text: t('members.subtitle') })),
    );
    if (this._error && !this._members) {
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
    if (!this._members) {
      this.paint(header, h('div', { class: 'panel', attrs: { 'aria-busy': 'true' } }, [0, 1, 2, 3].map(() => h('div', { class: 'skeleton row' }))));
      return;
    }
    if (!this._search) {
      this._search = h('input', {
        class: 'input',
        part: 'input filter',
        type: 'search',
        attrs: { placeholder: t('members.filter'), 'aria-label': t('members.filter'), 'data-focus-key': 'filter' },
        on: {
          input: (event) => {
            this._query = event.target.value;
            this.renderRows();
          },
        },
      });
    }
    this._tbody = h('tbody');
    this.renderRows();
    this.paint(
      header,
      h('div', { class: 'toolbar', part: 'toolbar' }, h('label', { class: 'search' }, icon('search'), this._search)),
      h(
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
              ['members.col_member', 'members.col_provider', 'members.col_groups', 'members.col_role', 'members.col_status', 'members.col_last_seen'].map((key) => h('th', { attrs: { scope: 'col' }, text: t(key) })),
              h('th', { attrs: { scope: 'col' } }, h('span', { class: 'sr-only', text: t('common.more_actions') })),
            ),
          ),
          this._tbody,
        ),
      ),
    );
  }

  renderRows() {
    const query = this._query.trim().toLowerCase();
    const visible = this._members.filter(
      (member) => !query || [member.name, member.email, member.provider, member.role, ...(member.groups || [])].some((text) => (text || '').toLowerCase().includes(query)),
    );
    if (!visible.length) {
      this._tbody.replaceChildren(h('tr', null, h('td', { class: 'muted', attrs: { colspan: '7' }, text: t('members.empty') })));
      return;
    }
    this._tbody.replaceChildren(...visible.map((member) => this.row(member)));
  }

  row(member) {
    const name = member.name || member.email || member.id;
    const isMe = this._me && this._me.id === member.id;
    const disabled = member.status === 'disabled';
    const groups = member.groups || [];
    const role = h(
      'select',
      {
        class: 'select sm',
        part: 'select role-select',
        attrs: { 'aria-label': t('members.role_label', { name }), 'data-focus-key': `role-${member.id}` },
        on: { change: (event) => this.update(member, { role: event.target.value }, event.target) },
      },
      ['member', 'admin'].map((value) => h('option', { value, selected: member.role === value, text: t(`members.role.${value}`) })),
    );
    const toggle = button(disabled ? t('members.enable') : t('members.disable'), {
      size: 'sm',
      kind: disabled ? '' : 'ghost',
      part: disabled ? 'enable-button' : 'disable-button',
      attrs: { 'data-focus-key': `status-${member.id}` },
    });
    toggle.addEventListener('click', async () => {
      if (!disabled) {
        const sure = await confirmDialog(this.shadowRoot, { title: t('members.disable_title', { name }), body: t('members.disable_body'), confirmLabel: t('members.disable'), danger: true });
        if (!sure) return;
      }
      this.update(member, { status: disabled ? 'active' : 'disabled' }, toggle);
    });
    return h(
      'tr',
      { class: disabled && 'disabled', part: 'row', dataset: { id: member.id } },
      h(
        'td',
        null,
        h(
          'div',
          { class: 'who' },
          h('span', { class: 'avatar sm', attrs: { 'aria-hidden': 'true' } }, initials(name)),
          h('div', null, h('span', { class: 'cell-main' }, name, isMe ? h('span', { class: 'pill outline you', text: t('common.you') }) : null), h('span', { class: 'cell-sub', text: member.email || '' })),
        ),
      ),
      h('td', { class: 'muted', text: member.provider || '' }),
      h(
        'td',
        null,
        h(
          'div',
          { class: 'chips' },
          groups.slice(0, MAX_GROUP_CHIPS).map((group) => h('span', { class: 'chip', text: group })),
          groups.length > MAX_GROUP_CHIPS ? h('span', { class: 'chip', title: groups.slice(MAX_GROUP_CHIPS).join(', '), text: `+${groups.length - MAX_GROUP_CHIPS}` }) : null,
          groups.length ? null : h('span', { class: 'muted', text: '—' }),
        ),
      ),
      h('td', null, role),
      h('td', null, h('span', { class: ['pill', disabled ? 'tone-danger' : 'tone-ok'], part: `pill status-${member.status}` }, h('span', { class: 'dot' }), h('span', { text: t(`members.status.${disabled ? 'disabled' : 'active'}`) }))),
      h('td', null, timeEl(member.last_seen_at, t('common.never'))),
      h('td', { class: 'actions' }, toggle),
    );
  }

  async update(member, changes, control) {
    const name = member.name || member.email || member.id;
    if (!this.emit('kc-member-update', { member, changes }, { cancelable: true })) {
      this.renderRows();
      return;
    }
    control.disabled = true;
    try {
      const updated = await this.api.updateMember(member.id, changes);
      const next = updated && updated.id ? updated : { ...member, ...changes };
      this._members = this._members.map((existing) => (existing.id === member.id ? { ...existing, ...next } : existing));
      this.notify(t('members.updated', { name }));
      this.emit('kc-member-updated', { member: next });
    } catch (err) {
      this.fail(err, 'update');
    }
    this.renderRows();
    const again = this.shadowRoot.querySelector(`[data-focus-key="${CSS.escape(control.dataset.focusKey || '')}"]`);
    if (again) again.focus();
  }
}
