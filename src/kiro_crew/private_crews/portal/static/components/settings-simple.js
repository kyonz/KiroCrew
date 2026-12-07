// The settings sections that are a handful of fields: <kc-settings-branding>,
// <kc-settings-limits>, and <kc-settings-json>, the editor any section without
// a page of its own gets (the whole document as JSON, validated by the server).

import { h } from './base.js';
import { t } from '../strings.js';
import { SettingsSection, field, numberInput, switchRow, textInput } from './settings-common.js';
import { kiroGhost } from './ghost-art.js';

const COLOR_RE = /^#[0-9a-fA-F]{6}$/;

export class KcSettingsBranding extends SettingsSection {
  static section = 'branding';
  static styles = `${SettingsSection.styles}
    .color { display: flex; gap: var(--_s2); align-items: center; }
    .color input[type="color"] { width: 44px; height: 36px; padding: 2px; border: 1px solid var(--_border-strong); border-radius: var(--_radius-sm); background: var(--_surface); cursor: pointer; }
    .preview { display: flex; align-items: center; gap: var(--_s3); padding: var(--_s4); border-radius: var(--_radius); border: 1px dashed var(--_border-strong); background: var(--_surface-2); }
    .preview .mark { display: grid; place-items: center; width: 34px; height: 34px; border-radius: var(--_radius-sm); color: #fff; font-weight: 700; }
    .preview .mark .kiro-ghost { width: 19px; height: 25px; display: block; overflow: visible; }
    .preview strong { color: var(--_fg-strong); font-size: 1.05em; }
  `;

  form() {
    const doc = this.doc;
    const mark = h('span', { class: 'mark', attrs: { 'aria-hidden': 'true' } });
    const name = h('strong');
    const refresh = () => {
      const color = COLOR_RE.test(doc.accent_color || '') ? doc.accent_color : '';
      mark.style.background = color || 'var(--_accent)';
      const label = (doc.product_name || '').trim() || t('product.default');
      name.textContent = label;
      if (doc.mascot === false) mark.textContent = label.slice(0, 1).toUpperCase();
      else mark.replaceChildren(kiroGhost());
    };
    const text = textInput(doc, 'accent_color', { placeholder: '#8e48ff', onInput: () => {
      if (COLOR_RE.test(text.value)) picker.value = text.value;
      refresh();
    } });
    const picker = h('input', {
      type: 'color',
      value: COLOR_RE.test(doc.accent_color || '') ? doc.accent_color : '#8e48ff',
      attrs: { 'aria-label': t('settings.branding.pick_color') },
      on: {
        input: (event) => {
          doc.accent_color = event.target.value;
          text.value = event.target.value;
          refresh();
        },
      },
    });
    refresh();
    return [
      h(
        'div',
        { class: 'panel card' },
        field(t('settings.branding.product_name'), textInput(doc, 'product_name', { placeholder: t('product.default'), onInput: refresh }), { hint: t('settings.branding.product_name_hint') }),
        field(t('settings.branding.accent_color'), h('div', { class: 'color' }, picker, text), { hint: t('settings.branding.accent_hint') }),
        field(t('settings.branding.logo_url'), textInput(doc, 'logo_url', { placeholder: 'https://…/logo.svg', type: 'url' }), { hint: t('settings.branding.logo_hint') }),
        switchRow(doc, 'mascot', t('ghosts.setting_label'), t('ghosts.setting_hint'), true, refresh),
        h('div', { class: 'preview', part: 'preview', attrs: { 'aria-label': t('settings.branding.preview') } }, mark, name),
      ),
    ];
  }
}

export class KcSettingsLimits extends SettingsSection {
  static section = 'limits';

  form() {
    return [
      h(
        'div',
        { class: 'panel card' },
        field(t('settings.limits.crews_per_member'), numberInput(this.doc, 'crews_per_member', { min: 1, max: 500, placeholder: '5' }), { hint: t('settings.limits.crews_per_member_hint') }),
      ),
    ];
  }
}

export class KcSettingsJson extends SettingsSection {
  heading() {
    const key = `settings.${this.sectionId}.title`;
    const title = t(key) === key ? this.sectionId : t(key);
    return { title, body: t('settings.json.body') };
  }

  form() {
    const area = h('textarea', {
      class: 'input',
      part: 'json',
      value: JSON.stringify(this.doc, null, 2),
      attrs: { rows: '16', spellcheck: 'false', 'aria-label': t('settings.json.label') },
    });
    this._area = area;
    return [h('div', { class: 'panel card' }, field(t('settings.json.label'), area, { hint: t('settings.json.hint') }))];
  }

  outgoing() {
    try {
      return JSON.parse(this._area ? this._area.value : '{}');
    } catch {
      return this.doc;
    }
  }

  async save(control) {
    try {
      JSON.parse(this._area.value);
    } catch {
      this.fail({ status: 400, message: t('settings.json.invalid') }, 'save');
      return;
    }
    return super.save(control);
  }
}
