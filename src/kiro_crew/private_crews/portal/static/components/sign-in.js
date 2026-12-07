// <kc-sign-in>: the sign-in card: one button per identity provider from
// GET /api/v1/info, the username and password form while local sign-in is on,
// and, on a development server, the dev sign-in form.
// Attributes: `fullscreen` (fill the viewport, centred) and `next`: the path to return to after signing in (default: the
// current page). Fires `kc-sign-in` (cancelable) with `{provider, url}`, and
// `kc-signed-in` (cancelable; by default the page goes to `next`) after a
// password sign-in.

import { KcElement, errorMessage, h, safeHttpUrl, showPoweredBy, supportUrl, withBusy } from './base.js';
import { product, t } from '../strings.js';
import { icon } from '../icons.js';
import { applyBranding, mascotOn } from './ghost-art.js';
import { ghostAside, ghostStyles } from './ghost-elements.js';

export class KcSignIn extends KcElement {
  static styles = `
    ${ghostStyles}
    :host { display: grid; place-items: center; padding: var(--_s8) var(--_s4); }
    :host([fullscreen]) { min-height: 100vh; }
    .card { width: min(400px, 100%); padding: var(--_s10) var(--_s8) var(--_s8); border: 1px solid var(--_border); border-radius: var(--_radius-lg); background: var(--_surface); box-shadow: var(--_shadow); display: grid; gap: var(--_s6); }
    .brand { display: grid; justify-items: center; gap: var(--_s4); text-align: center; }
    .logo { width: 48px; height: 48px; border-radius: var(--_radius); object-fit: contain; }
    .mark { display: grid; place-items: center; width: 48px; height: 48px; border-radius: var(--_radius); background: var(--_accent); color: var(--_accent-fg); }
    h1 { font-size: 1.35em; }
    .brand p { color: var(--_muted); }
    .providers { display: grid; gap: var(--_s2); }
    .provider { height: 42px; justify-content: center; font-weight: 500; }
    .provider .icon { color: var(--_muted); }
    .divider { display: flex; align-items: center; gap: var(--_s3); color: var(--_muted); font-size: 0.82em; text-transform: uppercase; letter-spacing: .06em; }
    .divider::before, .divider::after { content: ""; flex: 1; height: 1px; background: var(--_border); }
    form { display: grid; gap: var(--_s3); }
    .dev-head { display: grid; gap: 2px; }
    .dev-head strong { color: var(--_fg-strong); font-weight: 600; font-size: 0.95em; }
    .footer { text-align: center; color: var(--_muted); font-size: 0.84em; display: grid; gap: var(--_s1); }
    .skeleton.line { height: 42px; }
  `;

  constructor() {
    super();
    this._info = null;
    this._error = null;
  }

  async load() {
    try {
      this._info = await this.api.info();
      applyBranding(this._info);
      this._error = null;
    } catch (err) {
      this._error = err;
    }
    this.render();
  }

  get next() {
    return this.getAttribute('next') || `${location.pathname}${location.search}${location.hash}`;
  }

  render() {
    const info = this._info;
    const logoUrl = info ? safeHttpUrl(info.logo_url, this.api.baseUrl || undefined) : '';
    const brand = h(
      'div',
      { class: 'brand', part: 'brand' },
      logoUrl
        ? h('img', { class: 'logo', part: 'logo', src: logoUrl, alt: '' })
        : mascotOn()
          ? h('kc-looking-ghost', { part: 'logo', attrs: { size: '64' } })
          : h('span', { class: 'mark', part: 'logo', attrs: { 'aria-hidden': 'true' } }, icon('crew', { size: 26 })),
      h('div', null, h('h1', { part: 'title', text: t('signin.title', { product: product() }) }), h('p', { part: 'subtitle', text: t('signin.subtitle') })),
    );
    const parts = [brand];
    if (this._error) {
      parts.push(h('div', { class: 'banner', part: 'error', attrs: { role: 'alert' } }, icon('alert'), h('p', { class: 'grow', text: errorMessage(this._error) })));
    } else if (!info) {
      parts.push(h('div', { class: 'providers', attrs: { 'aria-busy': 'true' } }, h('div', { class: 'skeleton line' }), h('div', { class: 'skeleton line' })));
    } else {
      const providers = info.providers || [];
      if (providers.length) {
        parts.push(
          h(
            'div',
            { class: 'providers', part: 'providers' },
            providers.map((provider) => {
              const url = this.api.loginUrl(provider.id, this.next);
              return h(
                'a',
                {
                  class: 'btn provider',
                  part: 'provider-button',
                  href: url,
                  on: {
                    click: (event) => {
                      if (!this.emit('kc-sign-in', { provider, url }, { cancelable: true })) event.preventDefault();
                    },
                  },
                },
                icon('shield'),
                h('span', { text: t('signin.with', { provider: provider.name || provider.id }) }),
              );
            }),
          ),
        );
      } else if (!info.dev_login && !info.local_login) {
        parts.push(h('div', { class: 'banner warn', part: 'notice' }, icon('info'), h('p', { class: 'grow', text: t('signin.none') })));
      }
      if (info.local_login) {
        if (providers.length) parts.push(h('div', { class: 'divider', attrs: { 'aria-hidden': 'true' }, text: t('signin.or') }));
        parts.push(this.passwordForm());
      }
      if (info.dev_login) {
        if (providers.length || info.local_login) parts.push(h('div', { class: 'divider', attrs: { 'aria-hidden': 'true' }, text: t('signin.or') }));
        parts.push(this.devForm());
      }
    }
    const footer = [h('span', { text: t('signin.footer') })];
    const help = supportUrl(info);
    if (help) footer.push(h('a', { part: 'support-link', href: help, target: '_blank', rel: 'noopener noreferrer', text: t('signin.support') }));
    if (showPoweredBy(info, product(), t('product.default'))) footer.push(h('span', { part: 'powered-by', text: t('brand.powered_by') }));
    parts.push(h('p', { class: 'footer', part: 'footer' }, footer));
    const card = h('main', { class: 'card', part: 'card' }, parts);
    if (!this.hasAttribute('fullscreen')) return this.paint(card);
    // Full screen, the card sits beside the onboarding panel with its floating ghosts.
    const aside = ghostAside({ productName: product(), logoUrl, headline: t('ghosts.signin_headline'), body: t('ghosts.signin_body') });
    this.paint(h('div', { class: 'shell', part: 'shell' }, aside, card));
  }

  passwordForm() {
    const error = h('p', { class: 'error-text', attrs: { role: 'alert' } });
    const submit = h('button', { type: 'submit', class: 'btn primary block', part: 'button password-submit', text: t('signin.password_submit') });
    const form = h(
      'form',
      { part: 'password-form', attrs: { 'aria-label': t('signin.password_title'), novalidate: true } },
      h('label', { class: 'field' }, h('span', { class: 'label', text: t('signin.username') }), h('input', { class: 'input', part: 'input', type: 'text', name: 'username', required: true, attrs: { autocomplete: 'username', spellcheck: 'false', autocapitalize: 'none' } })),
      h('label', { class: 'field' }, h('span', { class: 'label', text: t('signin.password') }), h('input', { class: 'input', part: 'input', type: 'password', name: 'password', required: true, attrs: { autocomplete: 'current-password' } })),
      error,
      submit,
    );
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const data = new FormData(form);
      const username = String(data.get('username') || '').trim();
      const password = String(data.get('password') || '');
      if (!username || !password) {
        error.textContent = t('signin.password_missing');
        return;
      }
      try {
        const answer = await withBusy(submit, this.api.passwordLogin(username, password, this.next), t('signin.signing_in'));
        if (this.emit('kc-signed-in', { member: answer.member }, { cancelable: true })) location.assign(this.next);
      } catch (err) {
        error.textContent = errorMessage(err);
        const field = form.querySelector('input[name="password"]');
        if (field) {
          field.value = '';
          field.focus();
        }
      }
    });
    return form;
  }

  devForm() {
    const form = h(
      'form',
      { method: 'post', action: this.api.devLoginUrl(), part: 'dev-form', attrs: { 'aria-label': t('signin.dev_title') } },
      h('div', { class: 'dev-head' }, h('strong', { text: t('signin.dev_title') }), h('span', { class: 'hint', text: t('signin.dev_hint') })),
      h('label', { class: 'field' }, h('span', { class: 'label', text: t('signin.email') }), h('input', { class: 'input', part: 'input', type: 'email', name: 'email', required: true, attrs: { autocomplete: 'email' } })),
      h('label', { class: 'field' }, h('span', { class: 'label', text: t('signin.name') }), h('input', { class: 'input', part: 'input', type: 'text', name: 'name', attrs: { autocomplete: 'name' } })),
      h('input', { type: 'hidden', name: 'next', value: this.next }),
      h('button', { type: 'submit', class: 'btn primary block', part: 'button dev-submit', text: t('signin.dev_submit') }),
    );
    form.addEventListener('submit', (event) => {
      if (!this.emit('kc-sign-in', { provider: { id: 'dev', name: t('signin.dev_title') }, url: form.action }, { cancelable: true })) event.preventDefault();
    });
    return form;
  }
}
