// <kc-settings-run-as>: whose Kiro account Crews run on. Which kinds of Crew may
// run on their owner's own account, what a new Crew of each kind takes by
// default, and the service accounts (Kiro identities the organization owns)
// with the Crew kinds and groups that may use each. A service account's
// KIRO_API_KEY is a write-only secret, stored sealed like every settings secret.

import { button, confirmDialog, h, iconButton, modal } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';
import { SettingsSection, field, listInput, secretInput, textInput } from './settings-common.js';

const KINDS = ['personal', 'team'];
const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const KEY_VAR = 'KIRO_API_KEY';

/** Checkboxes for `obj[key]`, a list of Crew kinds; absent means every kind. */
function kindChecks(obj, key, legend, onChange) {
  const current = () => (Array.isArray(obj[key]) ? obj[key] : KINDS);
  return h(
    'fieldset',
    { class: 'field', part: 'kinds' },
    h('legend', { class: 'label', text: legend }),
    h(
      'div',
      { class: 'checks' },
      KINDS.map((kind) =>
        h(
          'label',
          { class: 'check' },
          h('input', {
            type: 'checkbox',
            checked: current().includes(kind),
            on: {
              change: (event) => {
                const next = KINDS.filter((k) => (k === kind ? event.target.checked : current().includes(k)));
                obj[key] = next;
                if (onChange) onChange();
              },
            },
          }),
          h('span', { text: t(`settings.run_as.kind_${kind}`) }),
        ),
      ),
    ),
  );
}

export class KcSettingsRunAs extends SettingsSection {
  static section = 'run_as';
  static styles = `${SettingsSection.styles}
    .accounts { display: grid; gap: var(--_s3); }
    .account { display: flex; align-items: center; gap: var(--_s4); padding: var(--_s4) var(--_s5); }
    .account .icon-box { display: grid; place-items: center; width: 36px; height: 36px; border-radius: var(--_radius-sm); background: var(--_accent-subtle); color: var(--_accent-text); flex: none; }
    .account .what { flex: 1; min-width: 0; display: grid; gap: 2px; }
    .account .what .row { display: flex; align-items: center; gap: var(--_s2); flex-wrap: wrap; }
    .checks { display: flex; gap: var(--_s5); flex-wrap: wrap; }
  `;

  get ownerKinds() {
    const owner = this.doc.owner || {};
    return Array.isArray(owner.kinds) ? owner.kinds : KINDS;
  }

  /** The values a new `kind` Crew may default to now. */
  defaultOptions(kind) {
    const out = [];
    if (this.ownerKinds.includes(kind)) out.push({ value: 'owner', text: t('settings.run_as.owner_option') });
    for (const account of this.doc.service_accounts || []) {
      const kinds = Array.isArray(account.kinds) ? account.kinds : KINDS;
      if (kinds.includes(kind) && !(account.groups && account.groups.length)) out.push({ value: `service:${account.id}`, text: account.name || account.id });
    }
    return out;
  }

  form() {
    const doc = this.doc;
    doc.service_accounts = Array.isArray(doc.service_accounts) ? doc.service_accounts : [];
    doc.owner = doc.owner && typeof doc.owner === 'object' ? doc.owner : {};
    doc.defaults = doc.defaults && typeof doc.defaults === 'object' ? doc.defaults : {};

    const list = h('div', { class: 'accounts', part: 'service-accounts' });
    if (!doc.service_accounts.length) {
      list.append(h('div', { class: 'panel empty' }, emptyArt(icon('key', { size: 24 }), 'pose-6'), h('h3', { text: t('settings.run_as.empty_title') }), h('p', { text: t('settings.run_as.empty_body') })));
    }
    for (const account of doc.service_accounts) list.append(this.accountRow(account));

    const defaults = KINDS.map((kind) => {
      const options = this.defaultOptions(kind);
      let chosen = doc.defaults[kind] || (this.ownerKinds.includes(kind) ? 'owner' : '');
      if (options.length && !options.some((o) => o.value === chosen)) {
        // What the section held is no longer allowed: take the first that is.
        chosen = options[0].value;
        doc.defaults[kind] = chosen;
      }
      const select = h(
        'select',
        { class: 'select', on: { change: (event) => { doc.defaults[kind] = event.target.value; } } },
        options.length ? null : h('option', { value: '', text: t('settings.run_as.no_default') }),
        options.map((o) => h('option', { value: o.value, selected: o.value === chosen, text: o.text })),
      );
      return field(t(`settings.run_as.default_${kind}`), select);
    });

    return [
      h(
        'div',
        { class: 'panel card', part: 'owner' },
        h('h3', { text: t('settings.run_as.owner_title') }),
        h('p', { class: 'hint', text: t('settings.run_as.owner_hint') }),
        kindChecks(doc.owner, 'kinds', t('settings.run_as.owner_kinds'), () => this.render()),
      ),
      h(
        'div',
        { class: 'panel card', part: 'accounts' },
        h('div', { class: 'switch-row' }, h('div', { class: 'text' }, h('h3', { text: t('settings.run_as.accounts') }), h('span', { class: 'hint', text: t('settings.run_as.accounts_hint') })), button(t('settings.run_as.add'), { size: 'sm', iconName: 'plus', part: 'add-account', onClick: () => this.edit(null) })),
        list,
      ),
      h('div', { class: 'panel card', part: 'defaults' }, h('h3', { text: t('settings.run_as.defaults_title') }), h('p', { class: 'hint', text: t('settings.run_as.defaults_hint') }), h('div', { class: 'grid2' }, defaults)),
    ];
  }

  accountRow(account) {
    const name = account.name || account.id;
    const kinds = (Array.isArray(account.kinds) ? account.kinds : KINDS).map((k) => t(`crew.kind.${k}`)).join(', ');
    const env = account.env || {};
    const keyRef = typeof env[KEY_VAR] === 'string' ? env[KEY_VAR] : '';
    const stored = keyRef.startsWith('vault:') ? this.secrets[keyRef.slice(6)] : null;
    const keyText = keyRef ? (stored ? t('settings.secret_set', { hint: stored.hint ? `••••${stored.hint}` : '••••' }) : keyRef.startsWith('vault:') ? t('settings.secret_set', { hint: '••••' }) : keyRef) : t('settings.run_as.no_key');
    return h(
      'div',
      { class: 'panel account', part: 'service-account' },
      h('span', { class: 'icon-box', attrs: { 'aria-hidden': 'true' } }, icon('key')),
      h(
        'div',
        { class: 'what' },
        h('div', { class: 'row' }, h('span', { class: 'cell-main', text: name }), h('span', { class: 'pill outline', text: kinds }), account.groups && account.groups.length ? h('span', { class: 'pill tone-info', text: t('settings.run_as.limited', { groups: account.groups.join(', ') }) }) : null),
        account.description ? h('span', { class: 'cell-sub', text: account.description }) : null,
        h('span', { class: 'cell-sub mono', text: [account.id, `${KEY_VAR} ${keyText}`].join(' · ') }),
      ),
      iconButton('pencil', t('settings.edit_named', { name }), { onClick: () => this.edit(account) }),
      iconButton('trash', t('settings.remove_named', { name }), { onClick: () => this.remove(account) }),
    );
  }

  async remove(account) {
    const name = account.name || account.id;
    const sure = await confirmDialog(this.shadowRoot, { title: t('settings.run_as.remove_title', { name }), body: t('settings.run_as.remove_body'), confirmLabel: t('common.remove'), danger: true });
    if (!sure) return;
    this.doc.service_accounts = this.doc.service_accounts.filter((a) => a !== account);
    for (const kind of KINDS) if (this.doc.defaults[kind] === `service:${account.id}`) delete this.doc.defaults[kind];
    this.render();
  }

  edit(existing) {
    const draft = structuredClone(existing || {});
    draft.env = draft.env && typeof draft.env === 'object' ? draft.env : {};
    const others = Object.keys(draft.env).filter((name) => name !== KEY_VAR);
    const body = h(
      'div',
      { class: 'stack' },
      h(
        'div',
        { class: 'grid2' },
        field(t('settings.field.id'), textInput(draft, 'id', { placeholder: 'eng-bot', attrs: { autofocus: !existing, readonly: existing ? true : undefined } }), { hint: existing ? t('settings.id_fixed') : t('settings.id_hint') }),
        field(t('settings.field.name'), textInput(draft, 'name', { placeholder: t('settings.run_as.name_placeholder') })),
      ),
      field(t('settings.run_as.description'), textInput(draft, 'description', { attrs: { maxlength: '200' } }), { hint: t('settings.run_as.description_hint') }),
      field(t('settings.run_as.api_key'), secretInput(draft.env, KEY_VAR, this.secrets, t('settings.run_as.api_key')), { hint: t('settings.run_as.api_key_hint') }),
      others.length ? h('p', { class: 'hint', text: t('settings.run_as.other_env', { names: others.join(', ') }) }) : null,
      kindChecks(draft, 'kinds', t('settings.run_as.kinds')),
      field(t('settings.run_as.groups'), listInput(draft, 'groups', { placeholder: 'engineering, platform' }), { hint: t('settings.run_as.groups_hint') }),
    );
    const done = button(existing ? t('settings.apply') : t('settings.run_as.add'), { kind: 'primary', type: 'submit' });
    const cancel = button(t('common.cancel'));
    const handle = modal(this.shadowRoot, {
      title: existing ? t('settings.run_as.edit_title', { name: existing.name || existing.id }) : t('settings.run_as.add_title'),
      subtitle: t('settings.dialog_hint'),
      body: [body],
      footer: [cancel, done],
      wide: true,
      part: 'service-account-dialog',
      onSubmit: () => {
        if (!ID_RE.test(draft.id || '')) {
          this.fail({ status: 400, message: t('settings.id_invalid') }, 'edit');
          return;
        }
        if (!existing && this.doc.service_accounts.some((a) => a.id === draft.id)) {
          this.fail({ status: 400, message: t('settings.id_taken') }, 'edit');
          return;
        }
        if (Array.isArray(draft.kinds) && !draft.kinds.length) {
          this.fail({ status: 400, message: t('settings.run_as.kinds_required') }, 'edit');
          return;
        }
        if (Array.isArray(draft.kinds) && draft.kinds.length === KINDS.length) delete draft.kinds;
        if (!Object.keys(draft.env).length) delete draft.env;
        const index = this.doc.service_accounts.indexOf(existing);
        if (index >= 0) this.doc.service_accounts[index] = draft;
        else this.doc.service_accounts.push(draft);
        handle.close();
        this.render();
      },
    });
    cancel.addEventListener('click', () => handle.close());
  }

  /** Leave out what equals the defaults, so a saved section reads like a hand-written one. */
  outgoing() {
    const doc = structuredClone(this.doc);
    if (doc.owner && Array.isArray(doc.owner.kinds) && doc.owner.kinds.length === KINDS.length) delete doc.owner.kinds;
    if (doc.owner && !Object.keys(doc.owner).length) delete doc.owner;
    if (doc.defaults && !Object.keys(doc.defaults).length) delete doc.defaults;
    if (doc.service_accounts && !doc.service_accounts.length) delete doc.service_accounts;
    return doc;
  }
}
