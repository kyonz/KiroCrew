// <kc-setup>: the first-boot screen. A server with no administrator shows only
// this: the setup code (unless the browser is on the server's own machine),
// then the first administrator's username, name, email and password. Fires
// `kc-setup-complete` with the new member once they are signed in.
// Attribute: `fullscreen`.

import { KcElement, errorMessage, h, withBusy } from './base.js';
import { product, t } from '../strings.js';
import { icon } from '../icons.js';
import { mascotOn } from './ghost-art.js';
import { ghostAside, ghostStyles } from './ghost-elements.js';

export class KcSetup extends KcElement {
  static styles = `
    ${ghostStyles}
    :host { display: grid; place-items: center; padding: var(--_s8) var(--_s4); }
    :host([fullscreen]) { min-height: 100vh; }
    .card { width: min(460px, 100%); padding: var(--_s10) var(--_s8) var(--_s8); border: 1px solid var(--_border); border-radius: var(--_radius-lg); background: var(--_surface); box-shadow: var(--_shadow); display: grid; gap: var(--_s6); }
    .brand { display: grid; justify-items: center; gap: var(--_s4); text-align: center; }
    .mark { display: grid; place-items: center; width: 48px; height: 48px; border-radius: var(--_radius); background: var(--_accent); color: var(--_accent-fg); }
    h1 { font-size: 1.35em; }
    .brand p { color: var(--_muted); }
    form { display: grid; gap: var(--_s4); }
    .code-box { display: grid; gap: var(--_s2); padding: var(--_s4); border-radius: var(--_radius); background: var(--_surface-2); border: 1px solid var(--_border); }
    .code-box .input { font-family: var(--_font-mono); letter-spacing: .08em; text-transform: uppercase; }
    .steps { display: flex; gap: var(--_s2); justify-content: center; color: var(--_muted); font-size: 0.82em; }
    .steps span[aria-current] { color: var(--_accent-text); font-weight: 600; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: var(--_s3); }
    .skeleton.line { height: 42px; }
    @media (max-width: 480px) { .two { grid-template-columns: 1fr; } }
  `;

  constructor() {
    super();
    this._state = null;
    this._error = null;
    this._formError = '';
  }

  async load() {
    try {
      this._state = await this.api.setupState();
      this._error = null;
    } catch (err) {
      this._error = err;
    }
    this.render();
  }

  render() {
    const brand = h(
      'div',
      { class: 'brand', part: 'brand' },
      mascotOn()
        ? h('kc-looking-ghost', { part: 'logo', attrs: { size: '64' } })
        : h('span', { class: 'mark', part: 'logo', attrs: { 'aria-hidden': 'true' } }, icon('shield', { size: 26 })),
      h('div', null, h('h1', { part: 'title', text: t('setup.title', { product: product() }) }), h('p', { part: 'subtitle', text: t('setup.subtitle') })),
    );
    const parts = [brand];
    if (this._error) {
      parts.push(h('div', { class: 'banner', attrs: { role: 'alert' } }, icon('alert'), h('p', { class: 'grow', text: errorMessage(this._error) })));
    } else if (!this._state) {
      parts.push(h('div', { class: 'skeleton line', attrs: { 'aria-busy': 'true' } }));
    } else if (!this._state.required) {
      parts.push(h('div', { class: 'banner info' }, icon('info'), h('p', { class: 'grow', text: t('setup.done_already') })), h('a', { class: 'btn primary block', href: '#/crews', text: t('setup.continue') }));
    } else {
      parts.push(this.form());
    }
    const card = h('main', { class: 'card', part: 'card' }, parts);
    if (!this.hasAttribute('fullscreen')) return this.paint(card);
    const aside = ghostAside({ productName: product(), headline: t('ghosts.setup_headline'), body: t('ghosts.setup_body') });
    this.paint(h('div', { class: 'shell', part: 'shell' }, aside, card));
  }

  form() {
    const min = this._state.password_min_length || 12;
    const input = (name, label, attrs = {}, hint = '') => {
      const id = `setup-${name}`;
      return h(
        'div',
        { class: 'field' },
        h('label', { class: 'label', attrs: { for: id }, text: label }),
        h('input', { class: 'input', id, name, attrs: { 'data-focus-key': name, spellcheck: 'false', ...attrs } }),
        hint ? h('span', { class: 'hint', text: hint }) : null,
      );
    };
    const submit = h('button', { type: 'submit', class: 'btn primary block', part: 'button submit', text: t('setup.submit') });
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' }, text: this._formError });
    const form = h(
      'form',
      { part: 'form', attrs: { novalidate: true, 'aria-label': t('setup.form_label') } },
      this._state.code_required
        ? h(
            'div',
            { class: 'code-box', part: 'code' },
            input('code', t('setup.code'), { autocomplete: 'one-time-code', placeholder: 'XXXX-XXXX-XXXX-XXXX', required: true, autofocus: true }),
            h('span', { class: 'hint', text: t('setup.code_hint') }),
            h('code', { class: 'hint', text: 'kirocrew private-crews admin setup-code' }),
          )
        : h('div', { class: 'banner info' }, icon('info'), h('p', { class: 'grow', text: t('setup.local_no_code') })),
      h('div', { class: 'two' }, input('username', t('setup.username'), { autocomplete: 'username', required: true, placeholder: 'admin', autofocus: !this._state.code_required }), input('name', t('setup.name'), { autocomplete: 'name' })),
      input('email', t('setup.email'), { type: 'email', autocomplete: 'email' }, t('setup.email_hint')),
      input('password', t('setup.password'), { type: 'password', autocomplete: 'new-password', required: true, minlength: String(min) }, t('setup.password_hint', { count: min })),
      input('confirm', t('setup.confirm'), { type: 'password', autocomplete: 'new-password', required: true }),
      error,
      submit,
    );
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form).entries());
      if ((data.password || '').length < min) return this.showError(form, error, t('setup.password_hint', { count: min }));
      if (data.password !== data.confirm) return this.showError(form, error, t('setup.mismatch'));
      const body = { username: (data.username || '').trim().toLowerCase(), password: data.password };
      if (data.name && data.name.trim()) body.name = data.name.trim();
      if (data.email && data.email.trim()) body.email = data.email.trim();
      if (data.code) body.code = data.code;
      try {
        const answer = await withBusy(submit, this.api.completeSetup(body), t('setup.working'));
        this.emit('kc-setup-complete', { member: answer.member });
      } catch (err) {
        this.showError(form, error, errorMessage(err));
      }
    });
    return form;
  }

  showError(form, node, message) {
    this._formError = message;
    node.textContent = message;
    const first = form.querySelector('input:invalid, input[name="code"], input[name="password"]');
    if (first) first.focus();
  }
}
