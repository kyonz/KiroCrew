// <kc-kiro-key>: the signed-in person's own Kiro API key, which Crews that run on
// their account use. Write-only: the page shows whether one is stored and its
// last characters, never the key. Fires `kc-kiro-key-set` / `kc-kiro-key-remove`
// (cancelable, before the request) and `kc-kiro-key-changed` with `{set, hint}`.

import { KcElement, button, confirmDialog, errorMessage, h, modal, relativeTime, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';

export class KcKiroKey extends KcElement {
  static styles = `
    .key { display: flex; align-items: center; gap: var(--_s4); padding: var(--_s5); flex-wrap: wrap; }
    .key .icon-box { display: grid; place-items: center; width: 40px; height: 40px; border-radius: var(--_radius); background: var(--_accent-subtle); color: var(--_accent-text); flex: none; }
    .key .what { flex: 1; min-width: 220px; display: grid; gap: 4px; }
    .key .what p { color: var(--_muted); font-size: 0.9em; max-width: 64ch; }
    .key .state { display: flex; align-items: center; gap: var(--_s2); flex-wrap: wrap; }
    .key .stored { display: inline-flex; align-items: center; gap: var(--_s2); height: 26px; padding: 0 var(--_s2); border-radius: var(--_radius-sm); background: var(--_surface-2); border: 1px dashed var(--_border-strong); font-family: var(--_font-mono); font-size: 0.85em; color: var(--_fg-strong); }
    .key .buttons { display: flex; gap: var(--_s2); }
    .skeleton.row { height: 84px; border-radius: var(--_radius-lg); }
  `;

  constructor() {
    super();
    this._state = null;
    this._error = null;
  }

  async load() {
    try {
      this._state = await this.api.kiroKey();
      this._error = null;
    } catch (err) {
      this._error = err;
      if (err.status === 401) this.fail(err, 'load');
    }
    this.render();
  }

  render() {
    if (this._error && !this._state) {
      this.paint(h('div', { class: 'banner', part: 'error', attrs: { role: 'alert' } }, icon('alert'), h('p', { class: 'grow', text: errorMessage(this._error) }), button(t('common.retry'), { size: 'sm', onClick: () => this.load() })));
      return;
    }
    if (!this._state) {
      this.paint(h('div', { class: 'skeleton row', attrs: { 'aria-busy': 'true' } }));
      return;
    }
    const stored = Boolean(this._state.set);
    const hint = this._state.hint ? `••••${this._state.hint}` : '••••';
    const state = stored
      ? h('div', { class: 'state' }, h('span', { class: 'stored', part: 'stored' }, icon('lock'), h('span', { text: t('kirokey.set', { hint }) })), this._state.updated_at ? h('span', { class: 'cell-sub', text: t('kirokey.updated', { when: relativeTime(this._state.updated_at) }) }) : null)
      : h('div', { class: 'state' }, h('span', { class: 'pill outline', part: 'unset', text: t('kirokey.unset') }));
    const buttons = stored
      ? [button(t('kirokey.replace'), { size: 'sm', part: 'replace-button', onClick: () => this.edit(), attrs: { 'data-focus-key': 'replace' } }), button(t('kirokey.remove'), { size: 'sm', kind: 'ghost', iconName: 'trash', part: 'remove-button', onClick: () => this.remove(), attrs: { 'data-focus-key': 'remove' } })]
      : [button(t('kirokey.add'), { size: 'sm', kind: 'primary', iconName: 'plus', part: 'add-button', onClick: () => this.edit(), attrs: { 'data-focus-key': 'add' } })];
    this.paint(
      h(
        'section',
        { class: 'panel key', part: 'kiro-key', attrs: { 'aria-label': t('kirokey.title') } },
        h('span', { class: 'icon-box', attrs: { 'aria-hidden': 'true' } }, icon('key', { size: 20 })),
        h('div', { class: 'what' }, h('h2', { class: 'cell-main', text: t('kirokey.title') }), h('p', { text: stored ? t('kirokey.body_set') : t('kirokey.body_unset') }), state),
        h('div', { class: 'buttons' }, buttons),
      ),
    );
  }

  edit() {
    const input = h('input', { class: 'input', type: 'password', part: 'input', attrs: { autofocus: true, required: true, autocomplete: 'off', spellcheck: 'false', 'aria-label': t('kirokey.input'), placeholder: t('kirokey.placeholder') } });
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' }, hidden: true });
    const save = button(t('kirokey.save'), { kind: 'primary', type: 'submit', part: 'submit-button' });
    const cancel = button(t('common.cancel'), { part: 'cancel-button' });
    const handle = modal(this.shadowRoot, {
      title: t('kirokey.dialog_title'),
      subtitle: t('kirokey.dialog_body'),
      body: [h('label', { class: 'field' }, h('span', { class: 'label', text: t('kirokey.input') }), input), error],
      footer: [cancel, save],
      part: 'dialog kiro-key-dialog',
      onSubmit: async () => {
        const key = input.value.trim();
        if (!key) {
          input.setAttribute('aria-invalid', 'true');
          error.textContent = t('kirokey.required');
          error.hidden = false;
          input.focus();
          return;
        }
        if (!this.emit('kc-kiro-key-set', {}, { cancelable: true })) return handle.close();
        try {
          this._state = await withBusy(save, this.api.setKiroKey(key));
          input.value = '';
          handle.close();
          this.render();
          this.notify(t('kirokey.saved'));
          this.emit('kc-kiro-key-changed', { set: true, hint: this._state.hint || null });
        } catch (err) {
          error.textContent = errorMessage(err);
          error.hidden = false;
        }
      },
    });
    cancel.addEventListener('click', () => handle.close());
  }

  async remove() {
    const sure = await confirmDialog(this.shadowRoot, { title: t('kirokey.remove_title'), body: t('kirokey.remove_body'), confirmLabel: t('kirokey.remove'), danger: true });
    if (!sure || !this.emit('kc-kiro-key-remove', {}, { cancelable: true })) return;
    try {
      await this.api.removeKiroKey();
      this._state = { set: false, hint: null, updated_at: null };
      this.render();
      this.notify(t('kirokey.removed'));
      this.emit('kc-kiro-key-changed', { set: false, hint: null });
    } catch (err) {
      this.fail(err, 'remove');
    }
  }
}
