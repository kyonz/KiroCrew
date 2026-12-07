// <kc-settings-sign-in>: how people sign in. The identity providers (OpenID
// Connect and SAML 2.0, every field of each, with a Test button that fetches
// the provider's discovery document or metadata before anything is saved), the
// addresses to register at the identity provider, the emails made admins at
// sign-in, the local sign-in switch and the session length. The server refuses
// a save that would leave no administrator able to sign in.

import { button, confirmDialog, copyText, errorMessage, h, iconButton, modal, withBusy } from './base.js';
import { t } from '../strings.js';
import { icon } from '../icons.js';
import { emptyArt } from './ghost-art.js';
import { SettingsSection, copyLine, field, listInput, numberInput, secretInput, switchRow, textInput } from './settings-common.js';

const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const SAML_SOURCES = ['metadata_url', 'metadata_file', 'inline'];

function samlSource(provider) {
  if (provider.metadata_url) return 'metadata_url';
  if (provider.metadata_file) return 'metadata_file';
  if (provider.sso_url || provider.idp_certificate) return 'inline';
  return 'metadata_url';
}

export class KcSettingsSignIn extends SettingsSection {
  static section = 'sign_in';
  static styles = `${SettingsSection.styles}
    .providers { display: grid; gap: var(--_s3); }
    .provider { display: grid; gap: var(--_s3); padding: var(--_s4) var(--_s5); }
    .provider .top { display: flex; align-items: center; gap: var(--_s3); }
    .provider .what { flex: 1; min-width: 0; display: grid; gap: 2px; }
    .provider .what .row { display: flex; align-items: center; gap: var(--_s2); flex-wrap: wrap; }
    .provider .urls { display: grid; gap: var(--_s2); padding-top: var(--_s3); border-top: 1px solid var(--_border); }
    .provider .urls .label { font-size: 0.84em; color: var(--_muted); font-weight: 500; }
    .admins { display: flex; flex-wrap: wrap; gap: var(--_s2); }
    .type-pick { display: grid; grid-template-columns: 1fr 1fr; gap: var(--_s2); }
    .type-pick label, .source-pick label { display: grid; gap: 2px; padding: var(--_s3); border: 1px solid var(--_border-strong); border-radius: var(--_radius); cursor: pointer; }
    .type-pick label:has(input:checked), .source-pick label:has(input:checked) { border-color: var(--_accent); box-shadow: 0 0 0 3px var(--_accent-subtle); }
    .type-pick input, .source-pick input { position: absolute; opacity: 0; pointer-events: none; }
    .type-pick label:focus-within, .source-pick label:focus-within { outline: 2px solid var(--_focus); outline-offset: 2px; }
    .source-pick { display: grid; grid-template-columns: repeat(3, 1fr); gap: var(--_s2); }
    details { border: 1px solid var(--_border); border-radius: var(--_radius); padding: var(--_s3) var(--_s4); }
    details summary { cursor: pointer; font-weight: 500; color: var(--_fg-strong); }
    details[open] summary { margin-bottom: var(--_s3); }
    .test-result { display: flex; gap: var(--_s2); align-items: flex-start; font-size: 0.9em; }
    .test-result.ok { color: var(--_ok); }
    .test-result.bad { color: var(--_danger); }
    .test-result dl { margin: 0; display: grid; grid-template-columns: max-content 1fr; gap: 2px var(--_s3); color: var(--_fg); }
    .test-result dt { color: var(--_muted); }
    .test-result dd { margin: 0; font-family: var(--_font-mono); overflow-wrap: anywhere; }
    @media (max-width: 640px) { .source-pick { grid-template-columns: 1fr; } }
  `;

  async loaded() {
    try {
      const members = await this.api.listMembers();
      this._admins = members.filter((m) => m.role === 'admin' && m.status === 'active');
    } catch {
      this._admins = [];
    }
  }

  copy(text) {
    copyText(text).then((ok) => this.notify(ok ? t('common.copied') : t('error.generic'), ok ? 'ok' : 'danger'));
  }

  urlsFor(provider) {
    const urls = this.view.urls || {};
    const fill = (template) => (template || '').replace('{id}', provider.id || '…');
    if ((provider.type || 'oidc') === 'saml') {
      return [
        [t('settings.sign_in.acs_url'), fill(urls.saml_acs_url)],
        [t('settings.sign_in.sp_metadata_url'), fill(urls.saml_metadata_url)],
        [t('settings.sign_in.sp_entity_id'), provider.sp_entity_id || fill(urls.saml_metadata_url)],
      ];
    }
    return [[t('settings.sign_in.redirect_uri'), urls.oidc_redirect_uri || '']];
  }

  form() {
    const doc = this.doc;
    doc.providers = Array.isArray(doc.providers) ? doc.providers : [];
    const list = h('div', { class: 'providers', part: 'providers' });
    if (!doc.providers.length) {
      list.append(h('div', { class: 'panel empty' }, emptyArt(icon('shield', { size: 24 }), 'pose-2'), h('h3', { text: t('settings.sign_in.empty_title') }), h('p', { text: t('settings.sign_in.empty_body') })));
    }
    for (const provider of doc.providers) list.append(this.providerRow(provider));
    const admins = this._admins || [];
    return [
      h(
        'div',
        { class: 'panel card' },
        h('div', { class: 'switch-row' }, h('div', { class: 'text' }, h('h3', { text: t('settings.sign_in.providers') }), h('span', { class: 'hint', text: t('settings.sign_in.providers_hint') })), button(t('settings.sign_in.add'), { size: 'sm', iconName: 'plus', part: 'add-provider', onClick: () => this.edit(null) })),
        list,
      ),
      h(
        'div',
        { class: 'panel card' },
        h('h3', { text: t('settings.sign_in.local_title') }),
        switchRow(doc, 'local_login', t('settings.sign_in.local_login'), t('settings.sign_in.local_login_hint'), true),
        field(t('settings.sign_in.session_hours'), numberInput(doc, 'session_hours', { min: 1, max: 168, placeholder: '12' }), { hint: t('settings.sign_in.session_hours_hint') }),
      ),
      h(
        'div',
        { class: 'panel card' },
        h('h3', { text: t('settings.sign_in.admins_title') }),
        field(t('settings.sign_in.admin_emails'), listInput(doc, 'admins', { placeholder: 'ada@example.com, grace@example.com', lower: true }), { hint: t('settings.sign_in.admin_emails_hint') }),
        h('div', { class: 'field' }, h('span', { class: 'label', text: t('settings.sign_in.current_admins') }), h('div', { class: 'admins' }, admins.length ? admins.map((m) => h('span', { class: 'chip', title: m.provider, text: `${m.name || m.email} · ${m.provider}` })) : h('span', { class: 'muted', text: t('common.none') }))),
      ),
    ];
  }

  providerRow(provider) {
    const type = provider.type || 'oidc';
    const name = provider.name || provider.id;
    const where = type === 'saml' ? provider.metadata_url || provider.metadata_file || provider.sso_url || '' : provider.issuer || '';
    return h(
      'div',
      { class: 'panel provider', part: 'provider' },
      h(
        'div',
        { class: 'top' },
        h('span', { class: 'avatar square', attrs: { 'aria-hidden': 'true' } }, icon('shield')),
        h(
          'div',
          { class: 'what' },
          h('div', { class: 'row' }, h('span', { class: 'cell-main', text: name }), h('span', { class: 'pill outline', text: t(`settings.sign_in.type_${type}`) }), h('span', { class: 'cell-sub mono', text: provider.id })),
          h('span', { class: 'cell-sub', text: where }),
        ),
        iconButton('pencil', t('settings.edit_named', { name }), { onClick: () => this.edit(provider) }),
        iconButton('trash', t('settings.remove_named', { name }), { onClick: () => this.remove(provider) }),
      ),
      h('div', { class: 'urls' }, this.urlsFor(provider).map(([label, url]) => h('div', { class: 'field' }, h('span', { class: 'label', text: label }), copyLine(url, t('settings.copy_named', { name: label }), (text) => this.copy(text))))),
    );
  }

  async remove(provider) {
    const name = provider.name || provider.id;
    const sure = await confirmDialog(this.shadowRoot, { title: t('settings.sign_in.remove_title', { name }), body: t('settings.sign_in.remove_body'), confirmLabel: t('common.remove'), danger: true });
    if (!sure) return;
    this.doc.providers = this.doc.providers.filter((p) => p !== provider);
    this.render();
  }

  oidcFields(draft) {
    return [
      field(t('settings.sign_in.issuer'), textInput(draft, 'issuer', { placeholder: 'https://login.example.com', type: 'url' }), { hint: t('settings.sign_in.issuer_hint') }),
      h(
        'div',
        { class: 'grid2' },
        field(t('settings.sign_in.client_id'), textInput(draft, 'client_id')),
        field(t('settings.sign_in.client_secret'), secretInput(draft, 'client_secret', this.secrets, t('settings.sign_in.client_secret')), { hint: t('settings.secret_hint') }),
      ),
      h(
        'details',
        null,
        h('summary', { text: t('settings.sign_in.advanced') }),
        h(
          'div',
          { class: 'grid2' },
          field(t('settings.sign_in.scopes'), listInput(draft, 'scopes', { placeholder: 'openid, email, profile' })),
          field(t('settings.sign_in.groups_claim'), textInput(draft, 'groups_claim', { placeholder: 'groups' })),
        ),
      ),
    ];
  }

  samlFields(draft) {
    const holder = h('div', { class: 'stack' });
    let source = samlSource(draft);
    const draw = () => {
      const parts = [];
      if (source === 'metadata_url') {
        parts.push(field(t('settings.sign_in.metadata_url'), textInput(draft, 'metadata_url', { placeholder: 'https://idp.example.com/app/metadata', type: 'url' }), { hint: t('settings.sign_in.metadata_url_hint') }));
      } else if (source === 'metadata_file') {
        parts.push(field(t('settings.sign_in.metadata_file'), textInput(draft, 'metadata_file', { placeholder: '/etc/kirocrew/idp-metadata.xml' }), { hint: t('settings.sign_in.metadata_file_hint') }));
      } else {
        const cert = h('textarea', {
          class: 'input',
          value: draft.idp_certificate || '',
          attrs: { rows: '5', placeholder: '-----BEGIN CERTIFICATE-----', spellcheck: 'false' },
          on: { input: (event) => { if (event.target.value.trim()) draft.idp_certificate = event.target.value; else delete draft.idp_certificate; } },
        });
        parts.push(
          field(t('settings.sign_in.sso_url'), textInput(draft, 'sso_url', { placeholder: 'https://idp.example.com/sso/saml', type: 'url' })),
          field(t('settings.sign_in.idp_certificate'), cert, { hint: t('settings.sign_in.idp_certificate_hint') }),
        );
      }
      parts.push(field(t('settings.sign_in.idp_entity_id'), textInput(draft, 'idp_entity_id', { placeholder: 'https://idp.example.com/entity' }), { hint: t(source === 'inline' ? 'settings.sign_in.idp_entity_id_inline' : 'settings.sign_in.idp_entity_id_hint') }));
      holder.replaceChildren(...parts);
    };
    const pick = h(
      'fieldset',
      { class: 'field', attrs: { role: 'radiogroup' } },
      h('legend', { class: 'label', text: t('settings.sign_in.saml_source') }),
      h(
        'div',
        { class: 'source-pick' },
        SAML_SOURCES.map((value) =>
          h(
            'label',
            null,
            h('input', {
              type: 'radio',
              name: 'saml-source',
              value,
              checked: source === value,
              on: {
                change: () => {
                  source = value;
                  for (const key of ['metadata_url', 'metadata_file', 'sso_url', 'idp_certificate']) delete draft[key];
                  draw();
                },
              },
            }),
            h('span', { class: 'cell-main', text: t(`settings.sign_in.source_${value}`) }),
          ),
        ),
      ),
    );
    draw();
    const signed = { want_assertions_signed: draft.want_assertions_signed };
    return [
      pick,
      holder,
      h(
        'details',
        null,
        h('summary', { text: t('settings.sign_in.advanced') }),
        h(
          'div',
          { class: 'stack' },
          h(
            'div',
            { class: 'grid2' },
            field(t('settings.sign_in.email_attribute'), textInput(draft, 'email_attribute', { placeholder: 'email' })),
            field(t('settings.sign_in.name_attribute'), textInput(draft, 'name_attribute', { placeholder: 'displayName' })),
            field(t('settings.sign_in.groups_attribute'), textInput(draft, 'groups_attribute', { placeholder: 'groups' })),
            field(t('settings.sign_in.sp_entity_id'), textInput(draft, 'sp_entity_id', { placeholder: t('settings.sign_in.sp_entity_default') })),
            field(t('settings.sign_in.clock_skew'), numberInput(draft, 'clock_skew_seconds', { min: 0, max: 600, placeholder: '120' })),
          ),
          switchRow(signed, 'want_assertions_signed', t('settings.sign_in.want_signed'), t('settings.sign_in.want_signed_hint'), true, (value) => {
            if (value) delete draft.want_assertions_signed;
            else draft.want_assertions_signed = false;
          }),
        ),
      ),
    ];
  }

  edit(existing) {
    const draft = structuredClone(existing || { type: 'oidc' });
    draft.type = draft.type || 'oidc';
    const typeFields = h('div', { class: 'stack' });
    const result = h('div', { attrs: { role: 'status', 'aria-live': 'polite' } });
    const drawType = () => {
      typeFields.replaceChildren(...(draft.type === 'saml' ? this.samlFields(draft) : this.oidcFields(draft)));
      result.replaceChildren();
    };
    const typePick = h(
      'fieldset',
      { class: 'field', attrs: { role: 'radiogroup', disabled: existing ? true : undefined } },
      h('legend', { class: 'label', text: t('settings.sign_in.type') }),
      h(
        'div',
        { class: 'type-pick' },
        ['oidc', 'saml'].map((value) =>
          h(
            'label',
            null,
            h('input', {
              type: 'radio',
              name: 'provider-type',
              value,
              checked: draft.type === value,
              on: {
                change: () => {
                  for (const key of Object.keys(draft)) if (!['id', 'name', 'allowed_domains', 'allowed_groups', 'admin_groups'].includes(key)) delete draft[key];
                  draft.type = value;
                  drawType();
                },
              },
            }),
            h('span', { class: 'cell-main', text: t(`settings.sign_in.type_${value}`) }),
            h('span', { class: 'hint', text: t(`settings.sign_in.type_${value}_hint`) }),
          ),
        ),
      ),
    );
    drawType();
    const admission = h(
      'div',
      { class: 'grid2' },
      field(t('settings.sign_in.allowed_domains'), listInput(draft, 'allowed_domains', { placeholder: 'example.com', lower: true }), { hint: t('settings.sign_in.allowed_domains_hint') }),
      field(t('settings.sign_in.allowed_groups'), listInput(draft, 'allowed_groups', { placeholder: 'engineering' }), { hint: t('settings.sign_in.allowed_groups_hint') }),
      field(t('settings.sign_in.admin_groups'), listInput(draft, 'admin_groups', { placeholder: 'crew-admins' }), { hint: t('settings.sign_in.admin_groups_hint') }),
    );
    const test = button(t('settings.sign_in.test'), { iconName: 'refresh', part: 'test-button' });
    test.addEventListener('click', () => this.test(draft, test, result));
    const done = button(existing ? t('settings.apply') : t('settings.sign_in.add'), { kind: 'primary', type: 'submit' });
    const cancel = button(t('common.cancel'));
    const handle = modal(this.shadowRoot, {
      title: existing ? t('settings.sign_in.edit_title', { name: existing.name || existing.id }) : t('settings.sign_in.add_title'),
      subtitle: t('settings.dialog_hint'),
      body: [
        typePick,
        h(
          'div',
          { class: 'grid2' },
          field(t('settings.field.id'), textInput(draft, 'id', { placeholder: 'okta', attrs: { autofocus: !existing, readonly: existing ? true : undefined } }), { hint: existing ? t('settings.id_fixed') : t('settings.sign_in.id_hint') }),
          field(t('settings.field.name'), textInput(draft, 'name', { placeholder: t('settings.sign_in.name_placeholder') }), { hint: t('settings.sign_in.name_hint') }),
        ),
        typeFields,
        h('h3', { class: 'label', text: t('settings.sign_in.admission') }),
        admission,
        result,
      ],
      footer: [test, h('span', { class: 'grow' }), cancel, done],
      wide: true,
      part: 'provider-dialog',
      onSubmit: () => {
        if (!ID_RE.test(draft.id || '')) {
          this.fail({ status: 400, message: t('settings.id_invalid') }, 'edit');
          return;
        }
        if (!existing && this.doc.providers.some((p) => p.id === draft.id)) {
          this.fail({ status: 400, message: t('settings.id_taken') }, 'edit');
          return;
        }
        if (draft.type === 'oidc') delete draft.type;
        const index = this.doc.providers.indexOf(existing);
        if (index >= 0) this.doc.providers[index] = draft;
        else this.doc.providers.push(draft);
        handle.close();
        this.render();
      },
    });
    cancel.addEventListener('click', () => handle.close());
  }

  async test(draft, control, result) {
    const candidate = structuredClone(draft);
    if (!candidate.id) candidate.id = 'test';
    if (candidate.type === 'oidc') delete candidate.type;
    try {
      const answer = await withBusy(control, this.api.testProvider(candidate), t('settings.sign_in.testing'));
      const detail = answer.detail || {};
      result.replaceChildren(
        h(
          'div',
          { class: 'test-result ok', part: 'test-ok' },
          icon('check'),
          h('div', null, h('strong', { text: t('settings.sign_in.test_ok') }), h('dl', null, Object.entries(detail).map(([key, value]) => [h('dt', { text: t(`settings.sign_in.detail_${key}`) }), h('dd', { text: String(value) })]))),
        ),
      );
    } catch (err) {
      result.replaceChildren(h('div', { class: 'test-result bad', part: 'test-failed' }, icon('alert'), h('span', { text: errorMessage(err) })));
    }
  }
}
