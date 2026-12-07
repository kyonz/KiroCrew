// <kc-set-password>: the page a one-time set-password link opens
// (#/set-password?token=...). It names the account, takes the new password
// twice, and signs the person in. Fires `kc-password-set` with the member.
// Attributes: `token`, `fullscreen`.

import { KcElement, errorMessage, h, withBusy } from './base.js';
import { product, t } from '../strings.js';
import { icon } from '../icons.js';

const MIN_CHARS = 12;

export class KcSetPassword extends KcElement {
  static styles = `
    :host { display: grid; place-items: center; padding: var(--_s8) var(--_s4); }
    :host([fullscreen]) { min-height: 100vh; }
    .card { width: min(420px, 100%); padding: var(--_s10) var(--_s8) var(--_s8); border: 1px solid var(--_border); border-radius: var(--_radius-lg); background: var(--_surface); box-shadow: var(--_shadow); display: grid; gap: var(--_s6); }
    .brand { display: grid; justify-items: center; gap: var(--_s4); text-align: center; }
    .mark { display: grid; place-items: center; width: 48px; height: 48px; border-radius: var(--_radius); background: var(--_accent); color: var(--_accent-fg); }
    h1 { font-size: 1.35em; }
    .brand p { color: var(--_muted); }
    form { display: grid; gap: var(--_s4); }
    .skeleton.line { height: 42px; }
  `;

  constructor() {
    super();
    this._account = null;
    this._error = null;
  }

  get token() {
    return this.getAttribute('token') || '';
  }

  async load() {
    try {
      this._account = await this.api.passwordLink(this.token);
      this._error = null;
    } catch (err) {
      this._error = err;
    }
    this.render();
  }

  render() {
    const who = this._account ? this._account.username : '';
    const parts = [
      h(
        'div',
        { class: 'brand', part: 'brand' },
        h('span', { class: 'mark', attrs: { 'aria-hidden': 'true' } }, icon('key', { size: 26 })),
        h('div', null, h('h1', { part: 'title', text: t('password.title') }), h('p', { part: 'subtitle', text: who ? t('password.for', { name: who, product: product() }) : t('password.subtitle') })),
      ),
    ];
    if (this._error) {
      parts.push(h('div', { class: 'banner', attrs: { role: 'alert' } }, icon('alert'), h('p', { class: 'grow', text: errorMessage(this._error) })), h('a', { class: 'btn block', href: '#/', text: t('password.to_sign_in') }));
    } else if (!this._account) {
      parts.push(h('div', { class: 'skeleton line', attrs: { 'aria-busy': 'true' } }));
    } else {
      parts.push(this.form());
    }
    this.paint(h('main', { class: 'card', part: 'card' }, parts));
  }

  form() {
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' } });
    const box = (name, label, hint) =>
      h(
        'div',
        { class: 'field' },
        h('label', { class: 'label', attrs: { for: `pw-${name}` }, text: label }),
        h('input', { class: 'input', id: `pw-${name}`, name, type: 'password', attrs: { autocomplete: 'new-password', required: true, autofocus: name === 'password' } }),
        hint ? h('span', { class: 'hint', text: hint }) : null,
      );
    const submit = h('button', { type: 'submit', class: 'btn primary block', part: 'button submit', text: t('password.submit') });
    const form = h('form', { part: 'form', attrs: { novalidate: true } }, h('input', { type: 'text', name: 'username', value: this._account.username, attrs: { autocomplete: 'username', hidden: true, readonly: true } }), box('password', t('password.new'), t('setup.password_hint', { count: MIN_CHARS })), box('confirm', t('setup.confirm')), error, submit);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form).entries());
      if ((data.password || '').length < MIN_CHARS) error.textContent = t('setup.password_hint', { count: MIN_CHARS });
      else if (data.password !== data.confirm) error.textContent = t('setup.mismatch');
      else {
        try {
          const answer = await withBusy(submit, this.api.setPassword(this.token, data.password), t('password.working'));
          this.emit('kc-password-set', { member: answer.member });
          return;
        } catch (err) {
          error.textContent = errorMessage(err);
        }
      }
      const input = form.querySelector('input[name="password"]');
      if (input) input.focus();
    });
    return form;
  }
}
